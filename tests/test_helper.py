"""Tests for the ollama-launcher helper. Run: python3 -I -B -m unittest discover -s tests"""

import datetime as dt
import http.client
import http.server
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HELPER = Path(__file__).resolve().parent.parent / "ollama-launcher"
loader = importlib.machinery.SourceFileLoader("ollama_launcher", str(HELPER))
spec = importlib.util.spec_from_loader("ollama_launcher", loader)
ol = importlib.util.module_from_spec(spec)
loader.exec_module(ol)

BIDI_OVERRIDE = chr(0x202E)  # built with chr() so no real bidi character sits in this file


def model(name, context, tools=True, blob="sha256-" + "a" * 64):
  return {"name": name, "context": context, "tools": tools, "blob": blob}


class TempCache(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmp.cleanup)
    patcher = mock.patch.object(ol, "CACHE_DIR", Path(self.tmp.name) / "cache")
    patcher.start()
    self.addCleanup(patcher.stop)


class Text(unittest.TestCase):
  def test_reads_meta_description_and_unescapes(self):
    page = '<head><meta name="description" content="Qwen2.5 is Alibaba&#39;s model.  Multilingual. "></head>'
    self.assertEqual(ol.parse_description(page), "Qwen2.5 is Alibaba's model. Multilingual.")

  def test_missing_description(self):
    self.assertEqual(ol.parse_description("<html></html>"), "")

  def test_markup_shaped_text_stays_plain_and_capped(self):
    page = '<meta name="description" content="&lt;img src=https://example.invalid/t&gt;' + "x" * 600 + '">'
    text = ol.parse_description(page)
    self.assertTrue(text.startswith("<img src="))  # shown as plain text by the QML
    self.assertLessEqual(len(text), ol.MAX_DESCRIPTION)

  def test_strips_bidi_and_control_characters(self):
    text = ol.clean_text("safe" + BIDI_OVERRIDE + "txt.exe\x00\x1b[31m\nnext", 100)
    self.assertNotIn(BIDI_OVERRIDE, text)
    self.assertNotIn("\x00", text)
    self.assertNotIn("\x1b", text)
    self.assertEqual(text, "safetxt.exe [31m next")

  def test_library_name(self):
    self.assertEqual(ol.library_name("qwen2.5:7b-32k", "qwen2.5:7b"), "qwen2.5")
    self.assertEqual(ol.library_name("qwen2.5:7b", ""), "qwen2.5")
    self.assertEqual(ol.library_name("someone/coder:latest", ""), "someone/coder")
    self.assertEqual(ol.library_name("../../etc:x", ""), "")
    self.assertEqual(ol.library_name("gpt-oss:20b", "dhiltgen/gpt-oss:20b-q4"), "gpt-oss")
    self.assertEqual(ol.library_name("mine:latest", "someone/coder:7b"), "someone/coder")

  def test_human_bytes_rejects_junk(self):
    self.assertEqual(ol.human_bytes(4683086978), "4.7 GB")
    for junk in (True, "x", -5, float("nan")):
      self.assertEqual(ol.human_bytes(junk), "")


class Time(unittest.TestCase):
  def test_future_stamp_counts_as_never(self):
    future = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=3)).isoformat()
    self.assertEqual(ol.age_sec(future), float("inf"))

  def test_past_and_missing(self):
    past = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=90)).isoformat()
    self.assertAlmostEqual(ol.age_sec(past), 90, delta=5)
    self.assertEqual(ol.age_sec(None), float("inf"))
    self.assertEqual(ol.age_sec("2026-01-01T00:00:00"), float("inf"))  # naive time


class Context(unittest.TestCase):
  def test_num_ctx(self):
    self.assertEqual(ol.num_ctx_from("num_ctx                        32768"), 32768)
    self.assertEqual(ol.num_ctx_from("temperature 0.2\nnum_ctx 8192\n"), 8192)
    self.assertIsNone(ol.num_ctx_from(None))

  def test_context_setting_inline_and_file(self):
    self.assertEqual(ol.context_setting("PATH=/x OLLAMA_CONTEXT_LENGTH=32768 OTHER=1"), 32768)
    self.assertEqual(ol.context_setting('# comment\nOLLAMA_CONTEXT_LENGTH="16384"\n'), 16384)
    self.assertIsNone(ol.context_setting("OLLAMA_HOST=0.0.0.0"))

  def test_environment_file_is_read(self):
    with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as handle:
      handle.write("OLLAMA_CONTEXT_LENGTH=65536\n")
    self.addCleanup(os.unlink, handle.name)
    shown = f"Environment=PATH=/usr/bin\nEnvironmentFiles={handle.name} (ignore_errors=no)\n"
    with mock.patch.object(ol.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, shown, "")):
      self.assertEqual(ol.server_default_context(), (65536, "server setting"))

  def test_default_when_unset(self):
    with mock.patch.object(ol.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "Environment=\nEnvironmentFiles=\n", "")):
      self.assertEqual(ol.server_default_context(), (4096, "Ollama default"))

  def test_weights_blob(self):
    mf = "# FROM qwen2.5:7b\nFROM /home/x/.ollama/models/blobs/sha256-" + "b" * 64 + "\nPARAMETER num_ctx 32768"
    self.assertEqual(ol.weights_blob(mf), "sha256-" + "b" * 64)
    self.assertEqual(ol.weights_blob("FROM qwen2.5:7b"), "")

  def test_short_tokens(self):
    self.assertEqual(ol.short_tokens(4096), "4k")
    self.assertEqual(ol.short_tokens(32768), "32k")
    self.assertEqual(ol.short_tokens(512), "512")


class Advice(unittest.TestCase):
  def test_small_context_points_to_larger_copy(self):
    notes = ol.advice(model("qwen2.5:7b", 4096), [model("qwen2.5:7b-32k", 32768)])
    self.assertEqual(len(notes), 1)
    self.assertIn("Only 4k context", notes[0])
    self.assertIn("Use qwen2.5:7b-32k instead", notes[0])

  def test_small_context_without_copy(self):
    self.assertIn("larger num_ctx", ol.advice(model("tiny:1b", 2048), [])[0])

  def test_large_context_with_tools_is_ready(self):
    self.assertEqual(ol.advice(model("qwen2.5:7b-32k", 32768), []), [])

  def test_no_tools(self):
    notes = ol.advice(model("gemma:2b", 32768, tools=False), [])
    self.assertEqual(len(notes), 1)
    self.assertIn("No tool support", notes[0])


class Models(TempCache):
  def fake_ollama(self, tags, show=None, ps=None):
    def fetch(url, timeout, body=None, key=""):
      if url.endswith("/api/tags"):
        return tags
      if url.endswith("/api/ps"):
        return ps or {"models": []}
      return (show or {}).get(body["model"], {})
    return mock.patch.object(ol, "fetch_json", side_effect=fetch)

  def test_malformed_tags_give_empty_list_not_a_crash(self):
    with self.fake_ollama({"models": {"x": 1}}), mock.patch.object(ol, "server_default_context", return_value=(4096, "d")):
      result = ol.list_models()
    self.assertTrue(result["ok"])
    self.assertEqual(result["models"], [])

  def test_lists_local_models_with_flat_warning_and_no_network(self):
    blob = "FROM /x/blobs/sha256-" + "c" * 64
    tags = {"models": [
      {"name": "qwen2.5:7b", "size": 4683087332, "details": {"parameter_size": "7.6B", "quantization_level": "Q4_K_M"}},
      {"name": "qwen2.5:7b-32k", "size": 4683086978, "details": {}},
      {"name": "gpt-oss:120b-cloud", "remote_host": "https://ollama.com:443"},
      {"name": "bad name; rm", "size": 1},
    ]}
    show = {
      "qwen2.5:7b": {"capabilities": ["completion", "tools"], "modelfile": blob},
      "qwen2.5:7b-32k": {"capabilities": ["completion", "tools"], "modelfile": blob,
                         "parameters": "num_ctx 32768", "details": {"parent_model": "qwen2.5:7b"}},
    }
    with self.fake_ollama(tags, show), mock.patch.object(ol, "server_default_context", return_value=(4096, "Ollama default")), \
         mock.patch.object(ol, "fetch_text", side_effect=AssertionError("models must not use the network")):
      result = ol.list_models()
    names = [m["name"] for m in result["models"]]
    self.assertEqual(names, ["qwen2.5:7b-32k", "qwen2.5:7b"])  # ready first; cloud and bad names dropped
    plain = result["models"][1]
    self.assertIsInstance(plain["warning"], str)
    self.assertIn("Use qwen2.5:7b-32k instead", plain["warning"])
    self.assertEqual(result["models"][0]["warning"], "")
    self.assertEqual(result["families"], ["qwen2.5"])
    self.assertTrue(result["descriptionsDue"])
    self.assertNotIn("blob", plain)


class Descriptions(TempCache):
  def test_budget_stops_slow_fetches_and_keeps_what_arrived(self):
    def slow(url, timeout):
      time.sleep(0.6)
      return '<meta name="description" content="About ' + url.rsplit("/", 1)[-1] + '">'
    with mock.patch.object(ol, "DESCRIPTIONS_BUDGET_SEC", 1), mock.patch.object(ol, "fetch_text", side_effect=slow):
      started = time.monotonic()
      result = ol.descriptions(["alpha", "beta", "gamma"])
      elapsed = time.monotonic() - started
    self.assertLess(elapsed, 1.8)
    self.assertEqual(result["changed"], 1)
    entries = ol.description_entries()
    self.assertEqual(entries["alpha"]["text"], "About alpha")
    self.assertNotIn("gamma", entries)

  def test_outage_keeps_old_text_and_waits_a_day(self):
    old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=8)).isoformat()
    ol.write_cache("library.json", {"entries": {"qwen2.5": {"text": "Old text", "checkedAt": old}}})
    with mock.patch.object(ol, "fetch_text", side_effect=urllib.error.URLError("down")):
      ol.descriptions(["qwen2.5"])
    entry = ol.description_entries()["qwen2.5"]
    self.assertEqual(entry["text"], "Old text")
    self.assertFalse(ol.description_due(entry))

  def test_rejects_bad_family_names(self):
    with mock.patch.object(ol, "fetch_text", side_effect=AssertionError("must not fetch")):
      self.assertEqual(ol.descriptions(["../../x", "UPPER", "a b"])["changed"], 0)

  def test_failed_cache_write_leaves_no_temp_file(self):
    ol.write_cache("x.json", {"bad": object()})
    leftovers = list(ol.CACHE_DIR.iterdir()) if ol.CACHE_DIR.exists() else []
    self.assertEqual(leftovers, [])


class Credit(TempCache):
  BALANCE = {"included": {"balance_usd": 42.5, "allowance_usd": 60,
                          "period": {"from": "2026-10-30T19:31:46Z", "until": "2026-11-30T19:31:46Z"}},
             "purchased": {"balance_usd": 5}}

  def setUp(self):
    super().setUp()
    key = Path(self.tmp.name) / "api.key"
    key.write_text("TEST-KEY\n")
    patcher = mock.patch.object(ol, "KEY_FILE", key)
    patcher.start()
    self.addCleanup(patcher.stop)

  def http_error(self, code, retry=None):
    headers = {"Retry-After": str(retry)} if retry else {}
    error = urllib.error.HTTPError(ol.BALANCE_URL, code, "x", headers, None)
    self.addCleanup(error.close)  # it wraps a buffer even without a body
    return error

  def test_parse_balance(self):
    record = ol.parse_balance(self.BALANCE)
    self.assertEqual(record["totalLeftUsd"], 47.5)
    self.assertEqual(record["allowanceUsd"], 60)
    self.assertEqual(record["resetsAt"], "2026-11-30T19:31:46+00:00")

  def test_overdrawn_included_balance(self):
    self.assertEqual(ol.parse_balance({"included": {"balance_usd": -1.25, "allowance_usd": 60}})["totalLeftUsd"], -1.25)

  def test_rejects_empty_or_bogus(self):
    for payload in ({}, {"included": {"balance_usd": "lots"}}, {"included": {"balance_usd": True}}):
      with self.assertRaises(ValueError):
        ol.parse_balance(payload)

  def test_success_is_shared_for_a_minute(self):
    with mock.patch.object(ol, "fetch_json", return_value=self.BALANCE) as fetch:
      first, second = ol.credit(), ol.credit()
    self.assertEqual(fetch.call_count, 1)
    self.assertEqual(fetch.call_args.kwargs["key"], "TEST-KEY")
    self.assertTrue(second["ok"])
    self.assertFalse(second["stale"])

  def test_rate_limit_is_waited_out_and_marks_old_reading_stale(self):
    self.cache_reading(resets=dt.timedelta(days=5))
    with mock.patch.object(ol, "fetch_json", side_effect=self.http_error(429, retry=600)) as fetch:
      first, second = ol.credit(), ol.credit()
    self.assertEqual(fetch.call_count, 1)
    self.assertTrue(second["ok"] and second["stale"])
    self.assertIn("429", second["error"])
    wait = (ol.parse_time(ol.read_cache("credit.json")["nextTryAt"]) - dt.datetime.now(dt.timezone.utc)).total_seconds()
    self.assertGreater(wait, 590)

  def cache_reading(self, resets, checked=dt.timedelta(0), due=dt.timedelta(0), error=""):
    """Cache a reading; the times are relative to now."""
    at = dt.datetime.now(dt.timezone.utc)
    good = {**ol.parse_balance(self.BALANCE), "resetsAt": ol.stamp(at + resets) if resets is not None else "",
            "checkedAt": ol.stamp(at + checked)}
    ol.write_cache("credit.json", {"good": good, "error": error, "nextTryAt": ol.stamp(at + due),
                                   "keyChangedAt": ol.key_changed_at()})

  def assertNoAmount(self, result):
    self.assertFalse(result["ok"])
    self.assertFalse([key for key in result if key.endswith("Usd")])

  def test_rejected_key_drops_the_old_reading(self):
    for code in (401, 403):
      with self.subTest(code=code):
        self.cache_reading(resets=dt.timedelta(days=5))
        with mock.patch.object(ol, "fetch_json", side_effect=self.http_error(code)):
          result = ol.credit()
        self.assertNoAmount(result)
        self.assertIn("rejected the API key", result["error"])
        self.assertIn("api.key", result["error"])
        self.assertNoAmount(ol.credit())  # the cached answer too

  def test_missing_key_drops_the_old_reading(self):
    self.cache_reading(resets=dt.timedelta(days=5))
    ol.KEY_FILE.write_text("")
    with mock.patch.object(ol, "fetch_json", side_effect=AssertionError("no key, no request")):
      result = ol.credit()
    self.assertNoAmount(result)
    self.assertIn("No Ollama API key", result["error"])

  def test_new_key_brings_the_amount_back(self):
    with mock.patch.object(ol, "fetch_json", side_effect=self.http_error(401)):
      ol.credit()
    with mock.patch.object(ol, "fetch_json", side_effect=AssertionError("same key, still waiting")):
      ol.credit()
    time.sleep(0.05)  # past the file system's clock tick
    ol.KEY_FILE.write_text("NEW-KEY\n")
    with mock.patch.object(ol, "fetch_json", return_value=self.BALANCE) as fetch:
      result = ol.credit()
    self.assertEqual(fetch.call_args.kwargs["key"], "NEW-KEY")
    self.assertEqual((result["ok"], result["stale"], result["error"]), (True, False, ""))
    self.assertEqual(result["totalLeftUsd"], 47.5)

  def test_unusable_key_file_says_so(self):
    for content in (b"KEY\nANOTHER\n", "K\u00c9Y".encode(), b"\xff\xfe"):
      with self.subTest(content=content):
        self.cache_reading(resets=dt.timedelta(days=5))
        ol.KEY_FILE.write_bytes(content)
        with mock.patch.object(ol, "fetch_json", side_effect=AssertionError("bad key, no request")):
          result = ol.credit()
        self.assertNoAmount(result)
        self.assertIn("api.key", result["error"])
        self.assertNotIn("Create one", result["error"])

  def test_cache_from_an_older_version_is_read_again(self):
    self.cache_reading(resets=dt.timedelta(days=5), due=dt.timedelta(minutes=10), error="ollama.com rejected the API key.")
    cache = ol.read_cache("credit.json")
    del cache["keyChangedAt"]
    ol.write_cache("credit.json", cache)
    with mock.patch.object(ol, "fetch_json", side_effect=self.http_error(401)):
      self.assertNoAmount(ol.credit())

  def test_fresh_reading_from_before_the_reset_is_read_again(self):
    self.cache_reading(resets=-dt.timedelta(seconds=5), checked=-dt.timedelta(seconds=20), due=dt.timedelta(seconds=40))
    with mock.patch.object(ol, "fetch_json", return_value=self.BALANCE) as fetch:
      first, second = ol.credit(), ol.credit()
    self.assertEqual(fetch.call_count, 1)
    self.assertTrue(first["ok"] and second["ok"])

  def test_reset_does_not_cut_a_rate_limit_short(self):
    self.cache_reading(resets=-dt.timedelta(seconds=5), checked=-dt.timedelta(minutes=5), due=dt.timedelta(minutes=5),
                       error="ollama.com answered HTTP 429.")
    with mock.patch.object(ol, "fetch_json", side_effect=AssertionError("rate limited")):
      self.assertNoAmount(ol.credit())

  def test_network_failure_keeps_the_amount_within_its_period(self):
    for resets in (dt.timedelta(days=5), None):  # None: no reset date known
      with self.subTest(resets=resets):
        self.cache_reading(resets=resets)
        with mock.patch.object(ol, "fetch_json", side_effect=urllib.error.URLError("offline")):
          result = ol.credit()
        self.assertTrue(result["ok"] and result["stale"])
        self.assertEqual(result["totalLeftUsd"], 47.5)

  def test_network_failure_after_the_reset_hides_the_amount(self):
    self.cache_reading(resets=-dt.timedelta(hours=1), checked=-dt.timedelta(days=1))
    with mock.patch.object(ol, "fetch_json", side_effect=urllib.error.URLError("offline")):
      result = ol.credit()
    self.assertNoAmount(result)
    self.assertIn("has reset since", result["error"])
    self.assertIn("Couldn't read the balance", result["error"])

  def test_reading_taken_after_a_late_reset_date_is_kept(self):
    # ollama.com can be slow to move the period on; the reading is still current.
    self.cache_reading(resets=-dt.timedelta(hours=1), checked=-dt.timedelta(minutes=5))
    with mock.patch.object(ol, "fetch_json", side_effect=urllib.error.URLError("offline")):
      self.assertTrue(ol.credit()["ok"])

  def test_redirect_is_not_followed_with_the_key(self):
    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
      def do_GET(self):
        hits.append((self.path, self.headers.get("Authorization")))
        if self.path == "/api/balance":
          self.send_response(302)
          self.send_header("Location", "/stolen")
          self.end_headers()
        else:
          self.send_response(200)
          self.end_headers()
          self.wfile.write(b"{}")

      def log_message(self, *args):
        pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    self.addCleanup(server.server_close)
    self.addCleanup(server.shutdown)
    url = f"http://127.0.0.1:{server.server_port}/api/balance"
    with self.assertRaises(urllib.error.HTTPError) as caught:
      ol.fetch_json(url, 5, key="SECRET")
    self.assertEqual(caught.exception.code, 302)
    caught.exception.close()
    self.assertEqual(hits, [("/api/balance", "Bearer SECRET")])


class Launch(TempCache):
  def test_model_names(self):
    for good in ("qwen2.5:7b", "qwen2.5:7b-32k", "someone/coder:latest", "llama3"):
      self.assertTrue(ol.MODEL_NAME.match(good), good)
    for bad in ("", "x;rm -rf ~", "a b", "$(id)", "-flag", "x:y:z", "a'b"):
      self.assertFalse(ol.MODEL_NAME.match(bad), bad)

  def test_script_runs_in_hostile_folder_with_local_model_everywhere(self):
    root = Path(self.tmp.name)
    marker = root / "PWNED"
    folder = root / "a b $(touch PWNED) `touch PWNED` it's\nz"
    folder.mkdir()
    stub_dir = root / "bin"
    stub_dir.mkdir()
    record = root / "record.json"
    stub = stub_dir / "opencode"
    stub.write_text(f'#!/bin/bash\nprintf \'%s\\0%s\\0%s\' "$PWD" "$OPENCODE_CONFIG_CONTENT" "$*" > {ol.shq(str(record))}\n')
    stub.chmod(0o755)
    script = ol.launch_script("qwen2.5:7b-32k", str(folder))
    subprocess.run(["bash", "-c", script], env={"PATH": f"{stub_dir}:/usr/bin:/bin", "HOME": str(root)},
                   cwd=root, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    pwd, config, args = record.read_text().split("\0")
    self.assertEqual(pwd, str(folder))
    self.assertEqual(args, "--standalone")
    selection = {"providerID": "ollama", "model": "qwen2.5:7b-32k"}
    self.assertEqual(json.loads(config), {"model": selection, "agents": {"title": {"model": selection}}})
    self.assertFalse(marker.exists())

  def fake_tags(self):
    return mock.patch.object(ol, "fetch_json", return_value={"models": [{"name": "qwen2.5:7b-32k"}]})

  def test_relative_folder_resolves_under_home(self):
    home = Path(self.tmp.name) / "home"
    (home / "work").mkdir(parents=True)
    with self.fake_tags(), mock.patch.dict(os.environ, {"HOME": str(home)}), \
         mock.patch.object(ol.subprocess, "Popen") as popen:
      result = ol.launch("qwen2.5:7b-32k", "work")
    self.assertTrue(result["ok"])
    self.assertIn(f"cd -- '{home / 'work'}'", popen.call_args.args[0][-1])

  def test_rejections_never_spawn(self):
    with self.fake_tags(), mock.patch.object(ol.subprocess, "Popen") as popen:
      self.assertIn("Not a model name", ol.launch("x;id", "/tmp")["error"])
      self.assertIn("isn't installed", ol.launch("other:1b", "/tmp")["error"])
      self.assertIn("Folder not found", ol.launch("qwen2.5:7b-32k", "/nonexistent/dir")["error"])
    popen.assert_not_called()

  def test_missing_terminal_is_reported(self):
    with self.fake_tags(), mock.patch.object(ol.subprocess, "Popen", side_effect=FileNotFoundError(2, "No such file")):
      result = ol.launch("qwen2.5:7b-32k", "/tmp")
    self.assertFalse(result["ok"])
    self.assertIn("Couldn't open a terminal", result["error"])


def library_row(name, badges, text="About it", age="1 year ago"):
  """One model as ollama.com/library lists it (2026-12-28)."""
  spans = "".join(f'<span  class="inline-flex items-center rounded-md bg-indigo-50">{b}</span>\n' for b in badges)
  return (f'<li  class="flex">\n<a href="/library/{name}" class="group w-full">\n<span class="truncate">{name}</span>'
          f'<p class="max-w-lg break-words text-md">{text}</p>{spans}<span >9M</span>'
          f'<span class="hidden sm:flex">Updated&nbsp;</span>\n<span >{age}</span></a></li>')


def version_row(name, text):
  return (f'<a href="/library/{name}" class="sm:hidden flex">\n<p class="block">{name}</p>\n'
          f'<p class="flex text-neutral-500">{text}</p></a>\n<a href="/library/{name}" class="block">{name}</a>')


class Catalog(TempCache):
  PAGE = "".join([library_row("plain", ["7b"]), library_row("coder", ["tools", "8b", "70b"], "Code &amp; more"),
                  library_row("both", ["tools", "cloud", "27b"]), library_row("cloudy", ["tools", "cloud"]),
                  library_row("embed", ["embedding", "33m"]), library_row("judge", ["tools", "decision", "4b"]),
                  library_row("../x", ["tools"])])
  VERSIONS = "".join([version_row("m:latest", "18GB - 19GB · 256K context window · Text · 1 week ago"),
                      version_row("m:27b", "18GB - 19GB · 256K context window · Text · 1 week ago"),
                      version_row("m:1b", "523MB · 40K context window · Text · 1 week ago"),
                      version_row("m:27b-mlx", "19GB · 256K context window · Text · 1 week ago"),
                      version_row("m:cloud", "- · 256K context window · Text · 1 week ago"),
                      version_row("other:1b", "1GB · 4K context window · Text · 1 week ago")])

  def test_lists_what_can_be_chatted_with_here_tools_first(self):
    models = ol.parse_catalog(self.PAGE)
    self.assertEqual([m["name"] for m in models], ["coder", "both", "plain"])
    self.assertEqual(models[0], {"name": "coder", "description": "Code & more", "facts": "8b · 70b · tools",
                                 "age": "1 year ago", "tools": True})
    self.assertEqual(models[1]["facts"], "27b · tools")
    self.assertEqual(models[2]["facts"], "7b · no tools")

  def test_each_fact_stands_alone(self):
    # The panel colors them one by one, split at " · ".
    row = library_row("a", ["vision", "tools", "thinking", "8b"])
    self.assertEqual(ol.parse_catalog(row)[0]["facts"], "8b · vision · tools · thinking")

  def test_text_from_the_page_is_plain(self):
    row = library_row("a", ["tools"], "x" + BIDI_OVERRIDE + "&lt;img src=y&gt;" + "z" * 500)
    text = ol.parse_catalog(row)[0]["description"]
    self.assertTrue(text.startswith("x<img src=y>"))  # shown as plain text by the QML
    self.assertLessEqual(len(text), ol.MAX_DESCRIPTION)

  def test_catalog_is_fetched_once_a_day(self):
    with mock.patch.object(ol, "fetch_text", return_value=self.PAGE) as fetch:
      first, second = ol.catalog(), ol.catalog()
    self.assertEqual(fetch.call_count, 1)
    self.assertEqual(fetch.call_args.args[0], "https://ollama.com/library")
    self.assertEqual(first, second)

  def test_old_list_beats_none(self):
    old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=9)).isoformat()
    for answer in ({"side_effect": urllib.error.URLError("down")}, {"return_value": "<html>redesigned</html>"}):
      with self.subTest(answer=answer), mock.patch.object(ol, "fetch_text", **answer):
        ol.write_cache("catalog.json", {})
        self.assertIn("still type a name", ol.catalog()["error"])
        ol.write_cache("catalog.json", {"models": [{"name": "kept"}], "checkedAt": old})
        self.assertEqual(ol.catalog()["models"], [{"name": "kept"}])

  def test_versions(self):
    tags = {"models": [{"name": "m:1b"}]}
    with mock.patch.object(ol, "fetch_text", return_value=self.VERSIONS) as fetch, \
         mock.patch.object(ol, "fetch_json", return_value=tags), mock.patch.object(ol, "memory_bytes", return_value=16_000_000_000):
      result = ol.versions("m")
      self.assertEqual(result, ol.versions("m"))
    self.assertEqual(fetch.call_count, 1)
    big, small = result["versions"]
    self.assertEqual((big["name"], big["facts"], big["installed"]), ("m:27b", "18 GB – 19 GB · 256K context", False))
    self.assertIn("Bigger than this computer's memory (16.0 GB)", big["warning"])
    self.assertEqual(small, {"name": "m:1b", "facts": "523 MB · 40K context", "installed": True, "warning": ""})

  def test_latest_is_kept_when_it_stands_alone(self):
    page = version_row("m:latest", "4.1GB · 32K context window · Text · 1 year ago")
    self.assertEqual([v["name"] for v in ol.parse_versions("m", page)], ["m:latest"])

  def test_versions_failures(self):
    with mock.patch.object(ol, "fetch_text", side_effect=AssertionError("must not fetch")):
      self.assertIn("Not a model name", ol.versions("../x")["error"])
    with mock.patch.object(ol, "fetch_text", side_effect=urllib.error.URLError("down")):
      self.assertIn("Couldn't get the versions", ol.versions("m")["error"])
    with mock.patch.object(ol, "fetch_text", return_value="<html></html>"):
      self.assertIn("no versions of m", ol.versions("m")["error"])


class AddAndRemove(TempCache):
  def serve(self, events=(), status=200, hang=False):
    """A stand-in Ollama; returns the requests it gets."""
    seen, test = [], self
    self.released = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
      def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"models": [{"name": "m:1"}]}')

      def answer(self):
        seen.append((self.command, self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
        self.send_response(status)
        self.end_headers()
        for event in events:
          self.wfile.write(json.dumps(event).encode() + b"\n")
        self.wfile.flush()
        if hang:
          test.released.wait(10)

      do_POST = do_DELETE = answer

      def log_message(self, *args):
        pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    self.addCleanup(server.server_close)
    self.addCleanup(server.shutdown)
    self.addCleanup(self.released.set)
    self.url = f"http://127.0.0.1:{server.server_port}"
    patcher = mock.patch.object(ol, "OLLAMA", self.url)
    patcher.start()
    self.addCleanup(patcher.stop)
    return seen

  def work(self, model="m:1"):
    """Run the worker here, with its notification and signal handler stubbed."""
    with mock.patch.object(ol.subprocess, "Popen") as notify, mock.patch.object(ol.signal, "signal"):
      return ol.pull_worker(model), notify

  def test_what_people_paste(self):
    for text, model in {
      "qwen3:8b": "qwen3:8b",
      "  qwen3  ": "qwen3",
      "ollama run qwen3:8b": "qwen3:8b",
      "ollama pull qwen3": "qwen3",
      "Ollama run qwen3:8b": "qwen3:8b",
      "ollama run --verbose qwen3:8b": "qwen3:8b",
      "ollama run --keepalive=5m qwen3:8b": "qwen3:8b",
      "ollama run qwen3:8b --keepalive 5m": "qwen3:8b",
      "ollama run qwen3:8b why is the sky blue": "qwen3:8b",
      "https://ollama.com/library/qwen3:8b": "qwen3:8b",
      "https://ollama.com/library/qwen3/tags": "qwen3",
      "https://www.ollama.com/library/qwen3?ref=x#top": "qwen3",
      "ollama.com/someone/coder:latest": "someone/coder:latest",
      "hf.co/user/Model-GGUF:Q4_K_M": "hf.co/user/Model-GGUF:Q4_K_M",
    }.items():
      self.assertEqual(ol.model_from_text(text), model, text)
    for text in ("", "qwen3 8b", "ollama run", "ollama run --keepalive 5m qwen3:8b", "-x", "$(id)", "a;b", "https://ollama.com/", "https://ollama.com/library/",
                 "https://ollama.com/library/tags", "rm -rf /"):
      self.assertEqual(ol.model_from_text(text), "", text)

  def test_bad_and_cloud_names_start_nothing(self):
    with mock.patch.object(ol.subprocess, "Popen") as popen:
      self.assertIn("Not a model name", ol.pull("two words")["error"])
      self.assertIn("cloud model", ol.pull("gpt-oss:120b-cloud")["error"])
    popen.assert_not_called()

  def test_one_download_at_a_time_and_the_worker_keeps_the_lock(self):
    kept = []

    def popen(argv, **options):
      self.assertEqual(argv[-2:], ["pull-worker", "m:1"])
      self.assertTrue(options["start_new_session"])
      kept.extend(os.dup(fd) for fd in options["pass_fds"])  # as the worker would

    with mock.patch.object(ol.subprocess, "Popen", side_effect=popen):
      self.assertEqual(ol.pull("m:1")["pull"]["state"], "running")
      self.assertIn("Already downloading m:1", ol.pull("other:1")["error"])
    self.assertEqual(ol.pull_status()["pull"]["state"], "running")
    os.close(kept.pop())  # the worker dies without a word
    died = ol.pull_status()["pull"]
    self.assertEqual(died["state"], "failed")
    self.assertIn("stopped", died["label"])
    self.assertNotIn("pid", ol.read_cache("pull.json"))

  def test_failed_start_is_reported_and_leaves_no_download(self):
    with mock.patch.object(ol.subprocess, "Popen", side_effect=OSError(11, "Try later")):
      self.assertIn("Couldn't start", ol.pull("m:1")["error"])
    self.assertEqual(ol.pull_status()["pull"]["state"], "none")

  def test_unwritable_cache_starts_nothing(self):
    with mock.patch.object(ol, "write_cache", return_value=False), mock.patch.object(ol.subprocess, "Popen") as popen:
      self.assertIn("Is the disk full?", ol.pull("m:1")["error"])
    popen.assert_not_called()

  def test_full_disk_is_named_in_the_notification(self):
    ol.write_cache("pull.json", {"model": "m:1", "state": "running"})
    with mock.patch.object(ol, "pull_events", return_value=[{"error": "write <b>x</b>: no space left on device"}]), \
         mock.patch.object(ol, "write_cache", return_value=False):
      _, notify = self.work()
    self.assertEqual(notify.call_args.args[0][-1], "write bx/b: no space left on device")
    self.assertEqual(ol.pull_status()["pull"]["state"], "none")  # not a download that "stopped"

  def test_progress_adds_up_the_layers(self):
    seen = self.serve([{"status": "pulling manifest"},
                       {"status": "pulling a", "digest": "a", "total": 3_000_000_000, "completed": 3_000_000_000},
                       {"status": "pulling b", "digest": "b", "total": 1_000_000_000}, {"status": "success"}])
    views = []
    write = ol.write_cache
    with mock.patch.object(ol, "PULL_SAVE_SEC", 0), \
         mock.patch.object(ol, "write_cache", side_effect=lambda name, value: (views.append(ol.pull_view(value)), write(name, value))):
      result, notify = self.work()
    self.assertEqual(seen, [("POST", "/api/pull", {"model": "m:1"})])
    self.assertTrue(result["ok"])
    self.assertEqual((views[-2]["label"], views[-2]["percent"]), ("3.0 GB of 4.0 GB · 75%", 75))
    self.assertEqual(ol.pull_status()["pull"]["state"], "done")
    self.assertIn("m:1 is ready", notify.call_args.args[0])

  def test_failures_say_why(self):
    for events, status, message in (
      ([{"error": "pull model manifest: file does not exist"}], 200, "no model called m:1"),
      ([{"error": "write: no space left on device"}], 200, "no space left"),
      ([{"error": "requires a newer version of Ollama"}], 412, "newer version"),
      ([{"status": "pulling manifest"}], 200, "cut off"),
    ):
      with self.subTest(message=message):
        self.serve(events, status)
        result, notify = self.work()
        self.assertFalse(result["ok"])
        self.assertIn(message, ol.pull_status()["pull"]["label"])
        self.assertIn("m:1 didn't download", notify.call_args.args[0])

  # The reason comes last, after a long signed address.
  LOST = 'pull model: Get "https://x.example/' + "b" * 300 + '": dial tcp: lookup x.example: no such host'

  def test_lost_connection_is_waited_out(self):
    part = {"status": "p", "digest": "a", "total": 100, "completed": 40}
    runs = iter([[{"error": self.LOST}], [part, {"error": self.LOST}], [{"status": "success"}]])
    labels = []
    with mock.patch.object(ol, "pull_events", side_effect=lambda model: next(runs)), \
         mock.patch.object(ol.time, "sleep", side_effect=lambda seconds: labels.append(ol.pull_view(ol.read_cache("pull.json")))):
      result, _ = self.work()
    self.assertTrue(result["ok"])
    self.assertEqual([view["state"] for view in labels], ["running", "running"])
    self.assertEqual(labels[0]["label"], "No connection. Trying again shortly")
    self.assertEqual(labels[1]["label"], "No connection. Trying again shortly · 40% saved")

  def test_retries_end_and_start_over_with_progress(self):
    amounts = iter([10, 20, *[20] * 50])
    events = lambda model: [{"digest": "a", "total": 100, "completed": next(amounts)}, {"error": self.LOST}]
    with mock.patch.object(ol, "PULL_RETRIES", 3), mock.patch.object(ol, "pull_events", side_effect=events) as pulls, \
         mock.patch.object(ol.time, "sleep"):
      result, _ = self.work()
    self.assertEqual(pulls.call_count, 5)  # the first, then the second made progress and got three more
    self.assertIn("connection was lost", result["error"])

  def test_what_counts_as_connection_trouble(self):
    for text in ("stream error: stream ID 1; INTERNAL_ERROR; received from peer", "http2: client connection lost",
                 "net/http: HTTP/1.x transport connection broken: x", "write: broken pipe", "net/http: request canceled",
                 "http2: server sent GOAWAY and closed the connection", "read: connection reset by peer", "unexpected EOF"):
      self.assertTrue(ol.CONNECTION_TROUBLE.search(text), text)
    for text in ("", "no space left on device", "requires a newer version of Ollama",
                 "There is no model called m:1. Check the name and tag on ollama.com.",
                 "Ollama isn't answering at 127.0.0.1:11434."):
      self.assertFalse(ol.CONNECTION_TROUBLE.search(text), text)

  def test_garbled_answers_from_ollama_read_as_not_answering(self):
    for error in (http.client.BadStatusLine("x"), http.client.IncompleteRead(b"")):
      with self.subTest(error=error), mock.patch.object(ol.urllib.request, "urlopen", side_effect=error):
        self.assertIn("isn't answering", ol.list_models()["error"])
        self.assertIn("isn't answering", ol.remove("m:1")["error"])

  def test_other_errors_are_not_retried(self):
    with mock.patch.object(ol, "pull_events", return_value=[{"error": "write: no space left on device"}]) as pulls, \
         mock.patch.object(ol.time, "sleep", side_effect=AssertionError("must not wait")):
      result, _ = self.work()
    self.assertEqual(pulls.call_count, 1)
    self.assertIn("no space left", result["error"])

  def test_error_text_is_plain_and_odd_state_is_ignored(self):
    view = ol.pull_view({"state": "failed", "model": "m:1", "error": "a" + BIDI_OVERRIDE + "\x1bb"})
    self.assertEqual(view["label"], "a b")
    for state in ({}, {"state": "running", "model": "x;y"}, {"state": ["running"], "model": "m:1"}):
      self.assertEqual(ol.pull_view(state)["state"], "none")
    odd = ol.pull_view({"state": "running", "model": "m:1", "completed": "9", "total": True})
    self.assertEqual((odd["label"], odd["percent"]), ("Starting…", 0))

  def test_cancel_stops_a_real_worker(self):
    seen = self.serve([{"status": "pulling a", "digest": "a", "total": 100, "completed": 1}], hang=True)
    helper = Path(self.tmp.name) / "helper"
    helper.write_text(HELPER.read_text().replace("http://127.0.0.1:11434", self.url))
    with mock.patch.object(ol, "__file__", str(helper), create=True), \
         mock.patch.dict(os.environ, {"OLLAMA_LAUNCHER_CACHE": str(ol.CACHE_DIR), "PATH": self.tmp.name}):
      self.assertTrue(ol.pull("m:1")["ok"])
    deadline = time.monotonic() + 10
    while not seen and time.monotonic() < deadline:
      time.sleep(0.02)
    self.assertEqual(seen[0][1], "/api/pull")
    self.assertTrue(ol.pull_cancel()["ok"])
    self.assertEqual(ol.pull_status()["pull"]["state"], "none")
    lock = ol.pull_lock()
    self.assertIsNotNone(lock)
    lock.close()

  def test_cancel_never_signals_a_process_that_is_not_the_worker(self):
    ol.write_cache("pull.json", {"state": "running", "model": "m:1", "pid": os.getpid()})
    lock = ol.pull_lock()  # a status check in another panel, say
    self.addCleanup(lock.close)
    clock = iter(range(0, 1000, 2))
    with mock.patch.object(ol.os, "kill", side_effect=AssertionError("not the worker")), \
         mock.patch.object(ol.time, "monotonic", side_effect=lambda: next(clock)):
      self.assertIn("didn't stop", ol.pull_cancel()["error"])

  def test_cancel_clears_an_old_failure(self):
    ol.write_cache("pull.json", {"state": "failed", "model": "m:1", "error": "x", "pid": os.getpid()})
    with mock.patch.object(ol.os, "kill", side_effect=AssertionError("nothing is running")):
      self.assertTrue(ol.pull_cancel()["ok"])
    self.assertEqual(ol.pull_status()["pull"]["state"], "none")

  def test_remove(self):
    seen = self.serve()
    self.assertEqual(ol.remove("m:1"), {"ok": True, "error": ""})
    self.assertEqual(seen, [("DELETE", "/api/delete", {"model": "m:1"})])
    self.assertIn("isn't installed", ol.remove("other:1")["error"])
    self.assertIn("Not a model name", ol.remove("x;id")["error"])
    self.assertEqual(len(seen), 1)

  def test_remove_failure_says_why(self):
    self.serve([{"error": "model is busy"}], 500)
    self.assertEqual(ol.remove("m:1")["error"], "Couldn't remove m:1: model is busy")

  def test_remove_note(self):
    self.assertEqual(ol.remove_note({"size": "4.7 GB"}, []), "Frees 4.7 GB.")
    self.assertIn("m:32k uses the same weights", ol.remove_note({"size": "4.7 GB"}, [{"name": "m:32k"}]))


class Folders(TempCache):
  def make(self, root, name, age_days, git=False):
    path = root / name
    path.mkdir()
    stamp = time.time() - age_days * 86400
    if git:
      (path / ".git").mkdir()
      (path / ".git" / "index").write_text("")
      os.utime(path / ".git" / "index", (time.time(), time.time()))  # worked on just now
    os.utime(path, (stamp, stamp))
    return path

  def test_base_first_then_most_recent_work(self):
    root = Path(self.tmp.name) / "Projects"
    root.mkdir()
    self.make(root, "old", 30)
    self.make(root, "newer", 2)
    self.make(root, "repo-touched-today", 60, git=True)
    self.make(root, ".hidden", 0)
    (root / "a-file.txt").write_text("not a folder")
    result = ol.list_folders(str(root))
    self.assertTrue(result["ok"])
    self.assertEqual([f["name"] for f in result["folders"][1:]], ["repo-touched-today", "newer", "old"])
    base = result["folders"][0]
    self.assertTrue(base["base"])
    self.assertEqual(base["path"], str(root.resolve()))

  def test_home_is_shown_as_tilde(self):
    home = Path(self.tmp.name)
    (home / "Projects").mkdir()
    with mock.patch.dict(os.environ, {"HOME": str(home)}):
      result = ol.list_folders("~/Projects")
    self.assertEqual(result["folders"][0]["name"], "~/Projects")

  def test_missing_base(self):
    result = ol.list_folders("/nonexistent/Projects")
    self.assertFalse(result["ok"])
    self.assertIn("Folder not found", result["error"])

  def test_names_are_plain_and_capped(self):
    root = Path(self.tmp.name) / "P"
    root.mkdir()
    (root / ("x" + BIDI_OVERRIDE + "y" * 100)).mkdir()
    name = ol.list_folders(str(root))["folders"][1]["name"]
    self.assertNotIn(BIDI_OVERRIDE, name)
    self.assertLessEqual(len(name), 80)

  def test_launch_uses_the_folder_and_saves_nothing(self):
    # Forgetting the pick between openings is the panel's job (open() resets
    # it); the helper's part is to keep no record of launch folders at all.
    folder = Path(self.tmp.name) / "work"
    folder.mkdir()
    before = sorted(ol.CACHE_DIR.rglob("*")) if ol.CACHE_DIR.exists() else []
    with mock.patch.object(ol, "fetch_json", return_value={"models": [{"name": "m:1"}]}), \
         mock.patch.object(ol.subprocess, "Popen") as popen:
      self.assertTrue(ol.launch("m:1", str(folder))["ok"])
    self.assertIn(f"cd -- '{folder}'", popen.call_args.args[0][-1])
    after = sorted(ol.CACHE_DIR.rglob("*")) if ol.CACHE_DIR.exists() else []
    self.assertEqual(before, after)

  def test_names_are_shown_as_they_are(self):
    root = Path(self.tmp.name) / "P"
    root.mkdir()
    for name in ("a&amp;b", " lead", "sp  ace"):
      (root / name).mkdir()
    names = {f["name"] for f in ol.list_folders(str(root))["folders"][1:]}
    self.assertEqual(names, {"a&amp;b", " lead", "sp  ace"})

  @unittest.skipIf(os.geteuid() == 0, "root can enter any folder")
  def test_folders_you_cannot_enter_are_left_out(self):
    root = Path(self.tmp.name) / "P"
    root.mkdir()
    (root / "open").mkdir()
    locked = root / "locked"
    locked.mkdir()
    locked.chmod(0)
    self.addCleanup(locked.chmod, 0o755)
    self.assertEqual([f["name"] for f in ol.list_folders(str(root))["folders"][1:]], ["open"])
    with mock.patch.object(ol, "fetch_json", return_value={"models": [{"name": "m:1"}]}), \
         mock.patch.object(ol.subprocess, "Popen") as popen:
      self.assertIn("Can't open", ol.launch("m:1", str(locked))["error"])
    popen.assert_not_called()

  def test_cap_reports_how_many_more(self):
    root = Path(self.tmp.name) / "P"
    root.mkdir()
    for i in range(ol.MAX_FOLDERS + 5):
      (root / f"d{i:03}").mkdir()
    result = ol.list_folders(str(root))
    self.assertEqual(len(result["folders"]), ol.MAX_FOLDERS + 1)  # plus the base
    self.assertEqual(result["more"], 5)

  def test_symlinked_folder_listed_and_broken_link_skipped(self):
    root = Path(self.tmp.name) / "P"
    root.mkdir()
    target = Path(self.tmp.name) / "elsewhere"
    target.mkdir()
    (root / "linked").symlink_to(target)
    (root / "broken").symlink_to(Path(self.tmp.name) / "missing")
    folders = ol.list_folders(str(root))["folders"][1:]
    self.assertEqual([(f["name"], f["path"]) for f in folders], [("linked", str(root / "linked"))])

  def test_command_line(self):
    root = Path(self.tmp.name) / "P"
    (root / "one").mkdir(parents=True)
    out = io.StringIO()
    with redirect_stdout(out):
      code = ol.main(["x", "folders", str(root)])
    self.assertEqual(code, 0)
    self.assertEqual([f["name"] for f in json.loads(out.getvalue())["folders"]][1:], ["one"])


class Manifest(unittest.TestCase):
  """What Omarchy needs from manifest.json; runs in the hook and in CI, where
  `omarchy plugin validate` isn't available."""

  def test_manifest(self):
    manifest = json.loads((HELPER.parent / "manifest.json").read_text())
    self.assertEqual(manifest["schemaVersion"], 1)
    self.assertEqual(manifest["id"], "io.github.john-c-houser-tech.ollama-launcher")
    self.assertEqual(manifest["kinds"], ["bar-widget"])
    entry = manifest["entryPoints"]["barWidget"]
    self.assertEqual(entry, "BarWidget.qml")
    self.assertTrue((HELPER.parent / entry).is_file())
    keys = {item["key"] for item in manifest["barWidget"]["schema"]}
    self.assertEqual(keys, set(manifest["barWidget"]["defaults"]))


class Qml(unittest.TestCase):
  def test_theme_colors_are_qualified(self):
    # Qt 6.12 added a Color type to QtQuick that hides the shell's, so a bare
    # Color.accent is undefined there.
    for name in ("BarWidget.qml", "Panel.qml"):
      text = (HELPER.parent / name).read_text()
      with self.subTest(name=name):
        self.assertIn("import qs.Commons as Commons\n", text)
        self.assertEqual(re.findall(r"(?<![.\w])Color\b.*", text), [])


class Main(unittest.TestCase):
  def test_unexpected_error_still_prints_json(self):
    out = io.StringIO()
    with mock.patch.object(ol, "run", side_effect=KeyError("boom")), redirect_stdout(out):
      code = ol.main(["x", "models"])
    self.assertEqual(code, 1)
    self.assertEqual(json.loads(out.getvalue()), {"ok": False, "error": "Helper error: KeyError"})


if __name__ == "__main__":
  unittest.main()
