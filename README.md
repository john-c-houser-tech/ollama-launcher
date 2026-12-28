# Ollama Launcher

An Omarchy bar widget that does four things:

- Shows the **Ollama Cloud credit** you have left, as the Nerd Font rocket (U+F135) followed by the amount, such as `$60`, with the allowance and reset date in the tooltip. If a refresh fails, the last amount stays, dimmed, until its reset date. If the key is missing or rejected, or that date has passed, a warning sign (U+F071) replaces the amount, and the tooltip and panel say why.
- Lists your **local Ollama models**, each with the description from its ollama.com library page and the facts that matter for coding with it: size, quantization, the context it actually runs with, and tool support.
- Opens **opencode on a model in one click** (or ↵ / Space), in `~/Projects` by default. The **Start in** line at the top of the panel (or `f`) switches to a list of the `projectDir` folder and its subfolders that you can enter, most recently worked in first (a git repo counts from its last stage or checkout; the 40 most recent are shown). A folder picked there applies until the panel closes; every opening starts at `projectDir` again.
- **Adds and removes models.** `+ Add` (or `a`) lists the models in the ollama.com library; type to search, and ↵ shows a model's versions with their download sizes. You can also enter an exact name such as `qwen3:8b`, an ollama.com link, or an `ollama run` command copied from a model's page. `x`, Delete or the trash icon removes the highlighted model, after asking and saying how much disk space that frees.

Models that won't work well in opencode are listed last, with a warning:

- **Small context.** A model with no `num_ctx` runs at Ollama's default (4,096 tokens on Ollama 0.40.7), which is too small for opencode's instructions and tool definitions; the start of a conversation can be cut off without warning. When another copy of the same weights has a larger context, the warning names it. A server-wide `OLLAMA_CONTEXT_LENGTH` in the `ollama` user unit (inline or in an `EnvironmentFile`) is taken into account.
- **No tool support.** opencode can't read files, edit or run commands with the model.

## Requirements

- Omarchy with the Quattro shell. It provides `uwsm-app`, `xdg-terminal-exec` and the Nerd Font the bar uses.
- Python 3.12 or newer. The helper uses the standard library only.
- [Ollama](https://ollama.com) running locally on `127.0.0.1:11434`.
- [opencode](https://opencode.ai) 2.x on your `PATH`, with an `ollama` provider pointing at the local Ollama.
- For the credit only: an ollama.com API key in `~/.config/omarchy/ollama-usage/api.key` (the same file the Ollama Usage plugin reads). Without one, set `showCredit` to `Off`.

## Install

From Plugin Depot, or:

```sh
omarchy plugin add https://github.com/john-c-houser-tech/ollama-launcher.git --enable
```

To add the credit key yourself:

```sh
mkdir -p ~/.config/omarchy/ollama-usage
install -m 600 /dev/null ~/.config/omarchy/ollama-usage/api.key
$EDITOR ~/.config/omarchy/ollama-usage/api.key
```

The plugin itself writes nothing outside its cache folder, and no opencode or Ollama configuration is changed. Models you add or remove are stored and deleted by Ollama.

## Remove

```sh
omarchy plugin remove io.github.john-c-houser-tech.ollama-launcher
rm -rf ~/.cache/omarchy/ollama-launcher
```

Leave `~/.config/omarchy/ollama-usage/api.key` in place if the Ollama Usage plugin still uses it.

## How the launch works

opencode 2.x normally connects to a shared background service, which ignores per-launch configuration. The launcher runs `opencode --standalone` with `OPENCODE_CONFIG_CONTENT` set to the chosen model, for both the main model and the `title` agent, so nothing in the session goes to a cloud model and `opencode.json` is never written. The session still appears in `opencode session list`.

The `ollama` provider in your opencode config must point at the local Ollama.

## Adding and removing models

The list has the library's most downloaded models first, with those that lack tool support at the end. Embedding and decision models are left out because they can't chat, and so are cloud-only models. The search looks at names, descriptions, sizes and abilities, so `vision` or `14b` works too. Versions made for Macs (`-mlx`) are left out, and one that is bigger than this computer's memory gets a warning. For a version that isn't listed, or a model someone else published, enter the exact name.

Ollama does the downloading, one model at a time. The download goes on with the panel closed and through a restart of the shell; a notification says when it is done or has failed. **Cancel** stops it. Ollama keeps what has arrived so far, so adding the same model again continues from there. If the internet connection drops, the download waits and tries again for about ten minutes or more before it gives up. Adding a model you already have updates it. Cloud models are turned away, because the list shows only models that run on your computer.

Removing a model frees no space while another copy, such as one with a larger `num_ctx`, uses the same weights; the question says so. A model that `opencode.json` names stays listed there after you remove it.

## Network use

- **Credit:** `ollama.com/api/balance`, with the API key in `~/.config/omarchy/ollama-usage/api.key`, every 15 minutes and when the panel opens. Answers and failures are cached under a lock in `~/.cache/omarchy/ollama-launcher/`, so bars on several monitors share one request, and a rate limit (`Retry-After`) or a rejected key is waited out; a changed key file is tried at the next refresh. The key is never sent along a redirect.
- **Descriptions:** each model family's `ollama.com/library/<name>` page, at most once a week, fetched after the model list is already showing and within a 12-second budget. A local model with no parent model is looked up under its own name, so a custom model's name is sent to ollama.com.
- **Models to add:** `ollama.com/library` when you open the add view, and a model's library page when you look at its versions. Each answer is kept for a day. The search runs on your computer; what you type isn't sent.

Everything else talks to Ollama at `127.0.0.1:11434`. When you add a model, Ollama downloads it from ollama.com, or from another registry if the name you typed includes one.

## Settings

Set them with `omarchy bar set io.github.john-c-houser-tech.ollama-launcher <key> <value>`:

| Key | Default | |
|---|---|---|
| `projectDir` | `~/Projects` | Folder opencode starts in (relative paths are under your home folder) |
| `creditRefreshMinutes` | `15` | 5–120 |
| `showCredit` | `On` | `Off` hides the amount and stops the balance requests |
| `fetchDescriptions` | `On` | `Off` stops the library-page requests, for the add view too: you then enter the exact name |

## Development

```sh
python3 -I -B -m unittest discover -s tests
omarchy plugin validate "$PWD"
```

The plugin folder is a symlink to this repo, and the shell doesn't hot-reload edits made through it: run `omarchy restart shell` after changing QML.
