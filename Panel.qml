import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Model list. Every string from Ollama or ollama.com is rendered as plain text.
Panel {
  id: root
  moduleName: "io.github.john-c-houser-tech.ollama-launcher"
  ipcTarget: "io.github.john-c-houser-tech.ollama-launcher"

  property var anchorItem: null
  property var hostWidget: null
  readonly property var barIdentity: hostWidget || root

  property var models: []
  property string error: ""
  property bool loading: false
  property string launchError: ""
  property int selectedIndex: 0
  property real lastMouseX: -1
  property real lastMouseY: -1
  property bool hoverArmed: false
  property bool descriptionsTried: false
  // Folder picker. Every opening starts in projectDir; a pick applies to the
  // launches from this opening only.
  property bool picking: false
  property var folders: []
  property int folderIndex: 0
  property string folderError: ""
  property int moreFolders: 0
  // Set once the user moves in the folder list, so a late answer doesn't
  // jump the highlight away from what they're looking at.
  property bool folderMoved: false
  // Adding a model: a text field in place of the list. The download itself
  // belongs to the helper and goes on with the panel closed.
  property bool adding: false
  property string addError: ""
  // What ollama.com offers, filtered here as the user types, then the
  // versions of the model they chose.
  property var catalog: []
  property string catalogError: ""
  property int catalogIndex: 0
  property string family: ""
  property var versions: []
  property int versionIndex: 0
  readonly property bool canBrowse: hostWidget && hostWidget.fetchDescriptions === true
  // A tag, link or command says exactly what to download; a bare word searches.
  readonly property bool exactName: /[:\/]|\S\s+\S/.test(addField.text)
  readonly property var matches: root.adding && !root.exactName ? root.search(addField.text) : []
  onMatchesChanged: root.catalogIndex = 0
  property var pull: ({})
  readonly property bool pulling: root.pull.state === "running"
  // The model waiting for a yes to its removal, by name: a refresh can
  // reorder the list meanwhile.
  property string removing: ""
  property string startPath: ""
  property string startName: ""
  readonly property string startLabel: root.startName !== "" ? root.startName : root.projectDir

  readonly property var credit: hostWidget ? hostWidget.credit : ({})
  readonly property string projectDir: hostWidget ? hostWidget.projectDir : "~/Projects"
  readonly property string helper: Qt.resolvedUrl("ollama-launcher").toString().replace(/^file:\/\//, "")
  readonly property color fg: root.bar ? root.bar.foreground : Commons.Color.foreground
  readonly property color dimmed: Qt.darker(fg, 1.4)
  readonly property string fontFamily: root.bar ? root.bar.fontFamily : Style.font.family

  // The theme's named palette. The shell passes on only a few of its hues, so
  // the rest are read from the theme file each time the panel opens.
  property var themeHues: ({})
  FileView {
    id: paletteFile
    path: Commons.Color.currentThemePath + "/colors.toml"
    printErrors: false
    onLoaded: {
      var found = {}
      var line = /^(\w+)\s*=\s*"(#[0-9a-fA-F]{6})"/gm
      for (var m; (m = line.exec(text()));) found[m[1]] = m[2]
      root.themeHues = found
    }
  }

  // A palette hue, moved toward the text shade until small text is readable.
  function hue(name) {
    var c = Qt.color(root.themeHues[name] || String(Commons.Color.accent))
    var paper = Util.luminance(Commons.Color.popups.background)
    for (var i = 0; i < 5; i++) {
      var ink = Util.luminance(c)
      if ((Math.max(ink, paper) + 0.05) / (Math.min(ink, paper) + 0.05) >= 4.5) break
      c = Util.mix(c, root.fg, 0.25)
    }
    return c
  }

  // What each fact is told apart by.
  readonly property var abilityHues: ({ "tools": "green", "thinking": "magenta", "vision": "blue", "audio": "yellow" })
  function factHue(fact) {
    if (root.abilityHues[fact]) return root.hue(root.abilityHues[fact])
    if (fact.indexOf("no tools") === 0) return root.dimmed
    if (/context/.test(fact)) return root.hue("cyan")
    if (/\d [KMGT]?B\b/.test(fact)) return root.hue("yellow")
    if (/^e?\d[\dx.]*[bm]$/i.test(fact)) return root.hue("blue")
    return root.dimmed
  }

  // A " · " separated line of facts, each in its own shade; abilities as tags.
  component Facts: Flow {
    id: facts
    property var owner: null
    property string line: ""
    spacing: Style.space(6)

    Repeater {
      model: facts.line === "" ? [] : facts.line.split(" · ")

      Rectangle {
        required property string modelData
        readonly property bool tag: !!facts.owner.abilityHues[modelData]
        readonly property var shade: facts.owner.factHue(modelData)
        width: Math.min(facts.width, factText.implicitWidth + (tag ? Style.space(10) : Style.space(2)))
        height: factText.implicitHeight + Style.space(4)
        radius: Style.space(3)
        color: tag ? Util.alpha(shade, 0.16) : "transparent"

        Text {
          id: factText
          anchors.centerIn: parent
          width: Math.min(implicitWidth, facts.width)
          text: parent.modelData
          textFormat: Text.PlainText
          elide: Text.ElideRight
          color: parent.shade
          font.family: facts.owner.fontFamily
          font.pixelSize: Style.font.caption
        }
      }
    }
  }

  // Marks the row the keys act on.
  component RowMark: Rectangle {
    anchors.left: parent.left
    anchors.verticalCenter: parent.verticalCenter
    width: Style.space(3)
    height: parent.height - Style.space(10)
    radius: width / 2
    color: Commons.Color.accent
  }

  // Held or double-tapped, Enter must not run through one view into the next,
  // from a search to a download or from a removal to opencode. What it is
  // asked to do right after a view changes is ignored, and a key that repeats
  // keeps extending the wait until it is let go. Clicks likewise.
  Timer { id: settling; interval: 450 }
  function settled() {
    if (!settling.running) return true
    settling.restart()
    return false
  }

  // Whether the pointer itself moved. A list that appears or scrolls under a
  // resting pointer also sends a position, which must not move the highlight.
  property bool pointerKnown: false
  function viewChanged() {
    settling.restart()
    root.pointerKnown = false
  }
  function pointerMoved(area, mouse) {
    var g = area.mapToGlobal(mouse.x, mouse.y)
    var moved = root.pointerKnown && root.hoverArmed && (g.x !== root.lastMouseX || g.y !== root.lastMouseY)
    root.lastMouseX = g.x
    root.lastMouseY = g.y
    root.pointerKnown = true
    return moved
  }

  readonly property color rowFill: Util.alpha(Commons.Color.accent, 0.13)

  onSelectedIndexChanged: if (typeof modelList !== "undefined" && modelList.count > 0)
    modelList.positionViewAtIndex(root.selectedIndex, ListView.Contain)

  function open() {
    root.controller.show()
    root.hoverArmed = false
    root.pointerKnown = false
    hoverArm.restart()
    root.launchError = ""
    root.descriptionsTried = false
    root.picking = false
    root.adding = false
    root.removing = ""
    root.startPath = ""
    root.startName = ""
    root.folders = []
    root.folderError = ""
    root.moreFolders = 0
    paletteFile.reload()
    refresh()
    checkPull()
    if (hostWidget) hostWidget.refreshCredit()
  }
  function openFromHotkey() { open() }
  function close() { root.controller.hide() }
  function toggle() { root.opened ? close() : open() }
  function switchPanel(direction) {
    if (root.bar && typeof root.bar.switchPanelFrom === "function")
      return root.bar.switchPanelFrom(root.barIdentity, direction)
    return false
  }

  function refresh() {
    if (listProc.running) { listProc.again = true; return }
    listProc.again = false
    root.loading = true
    listProc.killed = false
    listProc.command = ["python3", "-I", "-B", root.helper, "models"]
    listProc.running = true
  }

  // Descriptions come from ollama.com in a separate run, after the list is
  // up, so a slow network never holds back the models. Once per opening.
  function fetchDescriptions(families) {
    if (root.descriptionsTried || descProc.running || !hostWidget || hostWidget.fetchDescriptions !== true) return
    root.descriptionsTried = true
    descProc.command = ["python3", "-I", "-B", root.helper, "descriptions"].concat(families.slice(0, 100))
    descProc.running = true
  }

  function launch(model) {
    if (!model || launchProc.running) return
    root.launchError = ""
    launchProc.command = ["python3", "-I", "-B", root.helper, "launch", String(model.name),
                          root.startPath !== "" ? root.startPath : root.projectDir]
    launchProc.running = true
  }

  function launchSelected() {
    if (root.models.length > 0) launch(root.models[root.selectedIndex])
  }

  // ---- Adding and removing models.
  function startAdding() {
    root.picking = false
    root.removing = ""
    root.addError = ""
    root.adding = true
    root.family = ""
    root.pointerKnown = false
    addField.text = ""
    Qt.callLater(addField.forceActiveFocus)
    if (root.canBrowse && !catalogProc.running) {
      root.catalogError = ""
      catalogProc.command = ["python3", "-I", "-B", root.helper, "catalog"]
      catalogProc.running = true
    }
  }

  function stopAdding() {
    root.adding = false
    root.family = ""
    viewChanged()
    keyCatcher.forceActiveFocus()
  }

  // Models whose name starts with the text, then those with it in the name,
  // then in the description or facts ("vision", "14b").
  function search(text) {
    var wanted = String(text).trim().toLowerCase()
    if (wanted === "") return root.catalog
    var found = [[], [], []]
    for (var i = 0; i < root.catalog.length; i++) {
      var m = root.catalog[i]
      var at = String(m.name).indexOf(wanted)
      if (at >= 0) found[at === 0 ? 0 : 1].push(m)
      else if ((String(m.description) + " " + String(m.facts)).toLowerCase().indexOf(wanted) >= 0) found[2].push(m)
    }
    return found[0].concat(found[1], found[2])
  }

  function submitAdd() {
    if (!settled()) return
    // Until the list is here, a bare word can't be told from a search.
    if (root.canBrowse && !root.exactName && root.catalog.length === 0 && catalogProc.running) return
    if (root.matches.length > 0) showVersions(root.matches[root.catalogIndex])
    else if (addField.text.trim() !== "") root.edit(["pull", addField.text])
  }

  function showVersions(model) {
    if (!model) return
    root.addError = ""
    root.versions = []
    root.versionIndex = 0
    root.family = String(model.name)
    viewChanged()
    keyCatcher.forceActiveFocus()
    lookUpVersions()
  }

  function lookUpVersions() {
    if (root.family === "") return
    if (versionsProc.running) {
      // Stop a lookup for another model; its exit starts this one.
      if (versionsProc.family !== root.family) versionsProc.running = false
      return
    }
    versionsProc.family = root.family
    versionsProc.command = ["python3", "-I", "-B", root.helper, "versions", root.family]
    versionsProc.running = true
  }

  function backToCatalog() {
    root.family = ""
    root.addError = ""
    root.pointerKnown = false
    addField.forceActiveFocus()
  }

  function pullSelected() {
    if (root.versions.length > 0) root.edit(["pull", String(root.versions[root.versionIndex].name)])
  }

  function askRemove(model) {
    if (!model || editProc.running) return
    root.launchError = ""
    root.removing = String(model.name)
  }

  function keepModel() {
    root.removing = ""
    viewChanged()
  }

  // One change at a time: download, stop a download, or remove.
  function edit(args) {
    if (editProc.running) return
    root.addError = ""
    root.launchError = ""
    pullCheck.outdated = true
    editProc.action = args[0]
    editProc.command = ["python3", "-I", "-B", root.helper].concat(args)
    editProc.running = true
  }

  function editDone(result) {
    viewChanged()
    var error = result.ok === true ? "" : String(result.error || "That didn't work.").slice(0, 300)
    if (editProc.action === "remove") {
      root.removing = ""
      root.launchError = error
      root.refresh()
    } else if (error !== "") {
      if (root.adding) root.addError = error
      else root.launchError = error
    } else {
      root.pull = result.pull || {}
      if (editProc.action === "pull" && root.adding) root.stopAdding()
    }
  }

  function checkPull() {
    if (pullCheck.running || editProc.running) return
    pullCheck.outdated = false
    pullCheck.command = ["python3", "-I", "-B", root.helper, "pull-status"]
    pullCheck.running = true
  }

  function togglePicker() {
    if (root.picking) { root.picking = false; return }
    root.picking = true
    root.removing = ""
    root.folderIndex = 0
    root.folderMoved = false
    root.folderError = ""
    if (!folderProc.running) {
      folderProc.killed = false
      folderProc.command = ["python3", "-I", "-B", root.helper, "folders", root.projectDir]
      folderProc.running = true
    }
  }

  function chooseFolder(folder) {
    if (!folder) return
    root.startPath = folder.base === true ? "" : String(folder.path)
    root.startName = folder.base === true ? "" : String(folder.name)
    root.launchError = ""
    root.picking = false
    viewChanged()
  }

  function chooseSelectedFolder() {
    if (root.folders.length > 0) chooseFolder(root.folders[root.folderIndex])
  }

  function creditLine() {
    var c = root.credit || {}
    if (!hostWidget || hostWidget.showCredit === false) return ""
    if (c.ok !== true) return c.error ? "Ollama Cloud: " + c.error : "Ollama Cloud credit: checking…"
    var line = "Ollama Cloud: " + hostWidget.money(c.totalLeftUsd) + " left"
    if (Number(c.allowanceUsd) > 0) line += " of " + hostWidget.money(c.allowanceUsd)
    var day = hostWidget.resetDay(c.resetsAt)
    if (day) line += " · resets " + day
    if (Number(c.purchasedUsd) > 0) line += " · includes " + hostWidget.money(c.purchasedUsd) + " purchased"
    if (c.stale) line += " · stale: " + String(c.error || "")
    return line
  }

  Timer { id: hoverArm; interval: 800; onTriggered: root.hoverArmed = true }
  Timer {
    id: listDeadline
    interval: 20000
    onTriggered: if (listProc.running) {
      // A killed run still delivers its partial output; `killed` keeps that
      // from replacing this message or the models already shown.
      listProc.killed = true
      listProc.running = false
      root.loading = false
      root.error = "Timed out reading models from Ollama."
    }
  }

  Timer { id: descDeadline; interval: 20000; onTriggered: if (descProc.running) descProc.running = false }

  Timer {
    interval: 1000
    repeat: true
    running: root.opened && root.pulling
    onTriggered: root.checkPull()
  }

  Process {
    id: pullCheck
    // Set when a change starts while this is reading, which makes its answer
    // older than the change.
    property bool outdated: false
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        if (pullCheck.outdated) return
        try {
          var next = JSON.parse(text).pull || {}
          var finished = root.pulling && next.state === "done"
          root.pull = next
          if (finished) {
            root.descriptionsTried = false  // the new model has none yet
            root.refresh()
          }
        } catch (e) {}
      }
    }
  }

  Timer {
    id: catalogDeadline
    interval: 30000
    onTriggered: { catalogProc.running = false; versionsProc.running = false }
  }

  Process {
    id: catalogProc
    onRunningChanged: if (running) catalogDeadline.restart()
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        try {
          var parsed = JSON.parse(text.length > 2097152 ? "{}" : text)
          root.catalog = Array.isArray(parsed.models) ? parsed.models : []
          root.catalogError = parsed.ok === true ? "" : String(parsed.error || "")
        } catch (e) {
          root.catalogError = "Couldn't get the list of models from ollama.com. You can still type a name."
        }
      }
    }
  }

  Process {
    id: versionsProc
    property string family: ""
    onRunningChanged: {
      if (running) catalogDeadline.restart()
      else if (family !== root.family) Qt.callLater(root.lookUpVersions)
    }
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        if (root.family === "" || versionsProc.family !== root.family) return
        root.viewChanged()
        try {
          var parsed = JSON.parse(text)
          if (parsed.family !== root.family) return
          root.versions = Array.isArray(parsed.versions) ? parsed.versions.slice(0, 100) : []
          root.addError = parsed.ok === true ? "" : String(parsed.error || "")
        } catch (e) {
          root.addError = "Couldn't get the versions from ollama.com."
        }
      }
    }
  }

  Process {
    id: editProc
    property string action: ""
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        var result = {}
        try { result = JSON.parse(text) } catch (e) {}
        root.editDone(result)
      }
    }
  }

  Process {
    id: listProc
    property bool killed: false
    property bool again: false  // asked for while running, so it may have missed a change
    onRunningChanged: {
      if (running) { listDeadline.restart(); return }
      listDeadline.stop()
      if (again) Qt.callLater(root.refresh)
    }
    onExited: root.loading = false
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        if (listProc.killed) return
        root.loading = false
        if (text.length > 1048576) { root.error = "Helper output too large."; return }
        var parsed
        try {
          parsed = JSON.parse(text)
        } catch (e) {
          root.error = "Couldn't read the helper's answer."
          return
        }
        // Keep the highlight on its model when others come or go.
        var selected = root.models[root.selectedIndex] ? String(root.models[root.selectedIndex].name) : ""
        root.models = Array.isArray(parsed.models) ? parsed.models.slice(0, 100) : []
        root.error = parsed.ok === true ? "" : String(parsed.error || "Couldn't list models.")
        var kept = root.models.findIndex(function(m) { return String(m.name) === selected })
        root.selectedIndex = kept >= 0 ? kept : Math.max(0, Math.min(root.selectedIndex, root.models.length - 1))
        if (!root.models.some(function(m) { return String(m.name) === root.removing })) root.removing = ""
        if (parsed.descriptionsDue === true && parsed.families && parsed.families.length > 0) {
          var families = []
          for (var i = 0; i < parsed.families.length; i++) families.push(String(parsed.families[i]))
          root.fetchDescriptions(families)
        }
      }
    }
  }

  Process {
    id: descProc
    onRunningChanged: running ? descDeadline.restart() : descDeadline.stop()
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        try {
          if (Number(JSON.parse(text).changed) > 0 && root.opened) root.refresh()
        } catch (e) {}
      }
    }
  }

  Timer {
    id: folderDeadline
    interval: 5000
    onTriggered: if (folderProc.running) {
      folderProc.killed = true  // its partial output must not replace this message
      folderProc.running = false
      root.folderError = "Timed out reading folders."
    }
  }

  Process {
    id: folderProc
    property bool killed: false
    onRunningChanged: running ? folderDeadline.restart() : folderDeadline.stop()
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        if (folderProc.killed) return
        try {
          var parsed = JSON.parse(text.length > 262144 ? "{}" : text)
          root.folders = Array.isArray(parsed.folders) ? parsed.folders.slice(0, 50) : []
          root.moreFolders = Math.max(0, Math.floor(Number(parsed.more) || 0))
          root.folderError = parsed.ok === true ? "" : String(parsed.error || "Couldn't list folders.")
        } catch (e) {
          root.folders = []
          root.folderError = "Couldn't read the helper's answer."
        }
        if (root.folderMoved) {
          root.folderIndex = Math.min(root.folderIndex, Math.max(0, root.folders.length - 1))
          return
        }
        // Start the highlight on the folder in use.
        root.folderIndex = 0
        for (var i = 0; i < root.folders.length; i++)
          if (root.startPath !== "" && String(root.folders[i].path) === root.startPath) root.folderIndex = i
      }
    }
  }

  Process {
    id: launchProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        try {
          var parsed = JSON.parse(text)
          if (parsed.ok === true) { root.close(); return }
          root.launchError = String(parsed.error || "Launch failed.").slice(0, 300)
        } catch (e) {
          root.launchError = "Launch failed."
        }
      }
    }
  }

  KeyboardPanel {
    id: panel
    anchorItem: root.anchorItem
    owner: root.barIdentity
    bar: root.bar
    open: root.opened
    centerOnBar: false
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(500))
    contentHeight: panel.fittedContentHeight(column.implicitHeight)

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      // The text field gets the keys while it has the focus. Should it lose
      // the focus, Esc still leads out.
      blocked: root.adding && root.family === "" && addField.activeFocus
      // Esc backs out of a question or the folder list before it closes the panel.
      onCloseRequested: {
        if (root.adding && root.family === "") root.stopAdding()
        else if (root.adding) root.backToCatalog()
        else if (root.removing !== "") root.removing = ""
        else if (root.picking) root.picking = false
        else root.close()
      }
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onMoveRequested: function(dx, dy) {
        if (dy === 0) return
        root.removing = ""
        if (root.adding && root.family === "") {
          root.catalogIndex = Math.max(0, Math.min(root.matches.length - 1, root.catalogIndex + dy))
        } else if (root.adding) {
          root.versionIndex = Math.max(0, Math.min(root.versions.length - 1, root.versionIndex + dy))
        } else if (root.picking) {
          if (root.folders.length > 0) {
            root.folderMoved = true
            root.folderIndex = Math.max(0, Math.min(root.folders.length - 1, root.folderIndex + dy))
          }
        } else if (root.models.length > 0) {
          root.selectedIndex = Math.max(0, Math.min(root.models.length - 1, root.selectedIndex + dy))
        }
      }
      // Return emits both returnRequested and activateRequested; Space only
      // the latter. One handler, so Return can't act twice.
      onActivateRequested: {
        if (!root.settled()) return
        if (root.adding && root.family === "") root.submitAdd()
        else if (root.adding) root.pullSelected()
        else if (root.removing !== "") root.edit(["remove", root.removing])
        else if (root.picking) root.chooseSelectedFolder()
        else root.launchSelected()
      }
      onDeleteRequested: if (!root.picking && !root.adding && root.models.length > 0) root.askRemove(root.models[root.selectedIndex])
      onTextKey: function(text) {
        if (root.adding) return
        if (text === "f") root.togglePicker()
        else if (text === "a") root.startAdding()
        else if (text === "r" && !root.picking) root.refresh()
      }

      Column {
        id: column
        width: parent.width
        spacing: Style.space(6)

        // ---- Header: title and credit.
        Column {
          x: Style.space(16)
          width: parent.width - Style.space(32)
          topPadding: Style.space(10)
          bottomPadding: Style.space(4)
          spacing: Style.space(2)

          Item {
            width: parent.width
            height: Math.max(title.implicitHeight, addButton.implicitHeight)

            Text {
              id: title
              anchors.verticalCenter: parent.verticalCenter
              text: root.adding ? (root.family !== "" ? "Add " + root.family : "Add a model") : (root.picking ? "Start opencode in" : "Local models")
              textFormat: Text.PlainText
              color: Commons.Color.accent
              font.family: root.fontFamily
              font.pixelSize: Style.font.title
              font.bold: true
            }

            Button {
              id: addButton
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              visible: !root.adding && !root.picking
              text: "+ Add"
              bordered: true
              foreground: Commons.Color.accent
              fontFamily: root.fontFamily
              fontSize: Style.font.caption
              onClicked: root.startAdding()
            }
          }

          Text {
            width: parent.width
            visible: text !== ""
            text: root.creditLine()
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            maximumLineCount: 4
            elide: Text.ElideRight
            color: root.credit.ok !== true ? (root.credit.error ? root.hue("red") : root.dimmed)
              : (root.credit.stale === true ? root.hue("yellow") : root.hue("cyan"))
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }
        }

        // ---- Start folder: click (or f) to choose another one.
        Rectangle {
          visible: !root.adding
          x: Style.space(8)
          width: parent.width - Style.space(16)
          height: startRow.implicitHeight + Style.space(12)
          radius: Style.cornerRadius
          color: (startArea.containsMouse || root.picking) ? Style.hoverFillFor(root.fg, Commons.Color.accent) : "transparent"
          border.width: 1
          border.color: Qt.darker(root.fg, 1.9)

          Row {
            id: startRow
            anchors.left: parent.left
            anchors.leftMargin: Style.space(8)
            anchors.right: parent.right
            anchors.rightMargin: Style.space(8)
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.space(8)

            Text {
              text: "Start in"
              textFormat: Text.PlainText
              color: root.dimmed
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              anchors.verticalCenter: parent.verticalCenter
            }

            Text {
              width: startRow.width - x - changeHint.implicitWidth - startRow.spacing
              text: root.startLabel
              textFormat: Text.PlainText
              elide: Text.ElideMiddle
              color: root.hue("blue")
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
              font.bold: true
              anchors.verticalCenter: parent.verticalCenter
            }

            Text {
              id: changeHint
              text: root.picking ? "esc back" : "f change"
              textFormat: Text.PlainText
              color: root.dimmed
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              anchors.verticalCenter: parent.verticalCenter
            }
          }

          MouseArea {
            id: startArea
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: root.togglePicker()
          }
        }

        PanelSeparator { width: parent.width }

        // ---- Model to add: search what ollama.com has, or say it exactly.
        Column {
          visible: root.adding
          x: Style.space(16)
          width: parent.width - Style.space(32)
          topPadding: Style.space(4)
          bottomPadding: Style.space(4)
          spacing: Style.space(8)

          TextField {
            id: addField
            width: parent.width
            visible: root.family === ""
            placeholderText: root.canBrowse ? "Search, or paste a link or exact name" : "qwen3:8b"
            maximumLength: 400
            foreground: root.fg
            font.family: root.fontFamily
            onAccepted: root.submitAdd()
            onTextEdited: root.addError = ""
            Keys.onEscapePressed: root.stopAdding()
            Keys.onDownPressed: root.catalogIndex = Math.max(0, Math.min(root.matches.length - 1, root.catalogIndex + 1))
            Keys.onUpPressed: root.catalogIndex = Math.max(0, root.catalogIndex - 1)
          }

          Text {
            width: parent.width
            visible: text !== ""
            text: {
              if (root.addError !== "") return root.addError
              if (root.family !== "") return root.versions.length === 0 ? "Reading versions…" : ""
              if (root.exactName) return ""
              if (!root.canBrowse) return "Type a name, or paste an ollama.com link or an \"ollama run\" command."
              if (root.catalog.length === 0) return root.catalogError !== "" ? root.catalogError : "Reading the list from ollama.com…"
              return root.matches.length === 0 ? "Nothing in the list matches. Enter tries it as a model name." : ""
            }
            textFormat: Text.PlainText
            wrapMode: Text.WordWrap
            color: root.addError === "" ? root.dimmed : (root.bar ? root.bar.urgent : Commons.Color.urgent)
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
          }

          Button {
            visible: !root.canBrowse || root.catalogError !== ""
            text: "Browse ollama.com"
            bordered: true
            foreground: root.fg
            fontFamily: root.fontFamily
            fontSize: Style.font.caption
            onClicked: {
              Quickshell.execDetached(["omarchy-launch-browser", "https://ollama.com/search"])
              root.close()
            }
          }
        }

        ListView {
          id: catalogList
          visible: root.adding && root.family === "" && count > 0
          width: parent.width
          height: visible ? Math.min(contentHeight, Style.space(420)) : 0
          clip: true
          spacing: Style.space(2)
          boundsBehavior: Flickable.StopAtBounds
          model: root.matches
          currentIndex: root.catalogIndex
          onCurrentIndexChanged: if (count > 0) positionViewAtIndex(currentIndex, ListView.Contain)
          onModelChanged: positionViewAtBeginning()

          delegate: Rectangle {
            id: catalogRow
            required property var modelData
            required property int index
            readonly property bool current: index === root.catalogIndex

            width: catalogList.width
            height: catalogText.implicitHeight + Style.space(14)
            radius: Style.cornerRadius
            color: current ? root.rowFill : "transparent"

            RowMark { visible: catalogRow.current }

            Column {
              id: catalogText
              anchors.left: parent.left
              anchors.leftMargin: Style.space(16)
              anchors.right: parent.right
              anchors.rightMargin: Style.space(16)
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(2)

              Item {
                width: parent.width
                height: catalogName.implicitHeight

                Text {
                  id: catalogName
                  anchors.left: parent.left
                  anchors.right: catalogAge.left
                  anchors.rightMargin: Style.space(8)
                  text: String(catalogRow.modelData.name || "")
                  textFormat: Text.PlainText
                  elide: Text.ElideRight
                  color: catalogRow.current ? Commons.Color.accent : (catalogRow.modelData.tools === true ? root.fg : root.dimmed)
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                  font.bold: true
                }

                Text {
                  id: catalogAge
                  anchors.right: parent.right
                  anchors.baseline: catalogName.baseline
                  text: String(catalogRow.modelData.age || "")
                  textFormat: Text.PlainText
                  color: root.dimmed
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }
              }

              Text {
                width: parent.width
                visible: text !== ""
                text: String(catalogRow.modelData.description || "")
                textFormat: Text.PlainText
                wrapMode: Text.WordWrap
                maximumLineCount: 2
                elide: Text.ElideRight
                color: root.dimmed
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
              }

              Facts {
                width: parent.width
                owner: root
                line: String(catalogRow.modelData.facts || "")
              }
            }

            MouseArea {
              id: catalogArea
              anchors.fill: parent
              hoverEnabled: true
              cursorShape: Qt.PointingHandCursor
              onPositionChanged: function(mouse) {
                if (root.pointerMoved(catalogArea, mouse)) root.catalogIndex = catalogRow.index
              }
              onClicked: if (root.settled()) root.showVersions(catalogRow.modelData)
            }
          }
        }

        ListView {
          id: versionList
          visible: root.adding && root.family !== "" && count > 0
          width: parent.width
          height: visible ? Math.min(contentHeight, Style.space(420)) : 0
          clip: true
          spacing: Style.space(2)
          boundsBehavior: Flickable.StopAtBounds
          model: root.versions
          currentIndex: root.versionIndex
          onCurrentIndexChanged: if (count > 0) positionViewAtIndex(currentIndex, ListView.Contain)

          delegate: Rectangle {
            id: versionRow
            required property var modelData
            required property int index
            readonly property string warning: String(modelData.warning || "")

            width: versionList.width
            height: versionText.implicitHeight + Style.space(14)
            radius: Style.cornerRadius
            readonly property bool current: index === root.versionIndex
            color: current ? root.rowFill : "transparent"

            RowMark { visible: versionRow.current }

            Column {
              id: versionText
              anchors.left: parent.left
              anchors.leftMargin: Style.space(16)
              anchors.right: parent.right
              anchors.rightMargin: Style.space(16)
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(2)

              Item {
                width: parent.width
                height: versionName.implicitHeight

                Text {
                  id: versionName
                  anchors.left: parent.left
                  anchors.right: versionFacts.left
                  anchors.rightMargin: Style.space(8)
                  text: String(versionRow.modelData.name || "")
                  textFormat: Text.PlainText
                  elide: Text.ElideMiddle
                  color: versionRow.current ? Commons.Color.accent : (versionRow.warning === "" ? root.fg : root.dimmed)
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                  font.bold: true
                }

                Row {
                  id: versionFacts
                  anchors.right: parent.right
                  anchors.verticalCenter: versionName.verticalCenter
                  spacing: Style.space(10)

                  Repeater {
                    model: (versionRow.modelData.installed === true ? ["✓ installed"] : [])
                      .concat(String(versionRow.modelData.facts || "").split(" · "))

                    Text {
                      required property string modelData
                      text: modelData
                      textFormat: Text.PlainText
                      color: modelData === "✓ installed" ? root.hue("green") : root.factHue(modelData)
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.caption
                    }
                  }
                }
              }

              Text {
                width: parent.width
                visible: versionRow.warning !== ""
                text: "⚠ " + versionRow.warning
                textFormat: Text.PlainText
                wrapMode: Text.WordWrap
                color: root.bar ? root.bar.urgent : Commons.Color.urgent
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
              }
            }

            MouseArea {
              id: versionArea
              anchors.fill: parent
              hoverEnabled: true
              cursorShape: Qt.PointingHandCursor
              onPositionChanged: function(mouse) {
                if (root.pointerMoved(versionArea, mouse)) root.versionIndex = versionRow.index
              }
              onClicked: if (root.settled()) root.edit(["pull", String(versionRow.modelData.name)])
            }
          }
        }

        // ---- The download, while it runs or after it failed.
        Column {
          visible: !root.adding && !root.picking && (root.pulling || root.pull.state === "failed")
          x: Style.space(16)
          width: parent.width - Style.space(32)
          topPadding: Style.space(4)
          bottomPadding: Style.space(6)
          spacing: Style.space(6)

          Text {
            width: parent.width
            text: (root.pulling ? "Downloading " : "Couldn't download ") + String(root.pull.model || "")
            textFormat: Text.PlainText
            elide: Text.ElideMiddle
            color: root.fg
            font.family: root.fontFamily
            font.pixelSize: Style.font.body
            font.bold: true
          }

          Rectangle {
            visible: root.pulling
            width: parent.width
            height: Style.space(4)
            radius: height / 2
            color: Qt.darker(root.fg, 2.6)

            Rectangle {
              width: parent.width * Math.max(0, Math.min(100, Number(root.pull.percent) || 0)) / 100
              height: parent.height
              radius: parent.radius
              color: Commons.Color.accent
            }
          }

          Item {
            width: parent.width
            height: Math.max(pullLabel.implicitHeight, pullButtons.implicitHeight)

            Text {
              id: pullLabel
              anchors.left: parent.left
              anchors.right: pullButtons.left
              anchors.rightMargin: Style.space(8)
              anchors.verticalCenter: parent.verticalCenter
              text: String(root.pull.label || "")
              textFormat: Text.PlainText
              wrapMode: Text.WordWrap
              color: root.pulling ? root.dimmed : (root.bar ? root.bar.urgent : Commons.Color.urgent)
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }

            Row {
              id: pullButtons
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(6)

              Button {
                visible: !root.pulling
                text: "Try again"
                bordered: true
                foreground: root.fg
                fontFamily: root.fontFamily
                fontSize: Style.font.caption
                onClicked: root.edit(["pull", String(root.pull.model)])
              }

              Button {
                text: root.pulling ? "Cancel" : "Dismiss"
                bordered: true
                foreground: root.fg
                fontFamily: root.fontFamily
                fontSize: Style.font.caption
                onClicked: root.edit(["pull-cancel"])
              }
            }
          }
        }

        // ---- Folder rows (while choosing).
        ListView {
          id: folderList
          visible: root.picking
          width: parent.width
          height: visible ? Math.min(contentHeight, Style.space(420)) : 0
          clip: true
          spacing: Style.space(2)
          boundsBehavior: Flickable.StopAtBounds
          model: root.folders
          currentIndex: root.folderIndex
          onCurrentIndexChanged: if (count > 0) positionViewAtIndex(currentIndex, ListView.Contain)

          delegate: Rectangle {
            id: folderRow
            required property var modelData
            required property int index
            readonly property bool current: index === root.folderIndex
            readonly property bool inUse: modelData.base === true ? root.startPath === "" : String(modelData.path) === root.startPath

            width: folderList.width
            height: folderName.implicitHeight + Style.space(14)
            radius: Style.cornerRadius
            color: (current || folderArea.containsMouse) ? root.rowFill : "transparent"

            RowMark { visible: folderRow.current }

            Text {
              id: folderName
              anchors.left: parent.left
              anchors.leftMargin: Style.space(16)
              anchors.right: folderMark.left
              anchors.rightMargin: Style.space(8)
              anchors.verticalCenter: parent.verticalCenter
              text: String(folderRow.modelData.name || "")
              textFormat: Text.PlainText
              elide: Text.ElideMiddle
              color: root.fg
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
              font.bold: folderRow.current
            }

            Text {
              id: folderMark
              anchors.right: parent.right
              anchors.rightMargin: Style.space(16)
              anchors.verticalCenter: parent.verticalCenter
              text: folderRow.inUse ? "✓" : (folderRow.modelData.base === true ? "default" : "")
              textFormat: Text.PlainText
              color: folderRow.inUse ? Commons.Color.accent : root.dimmed
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }

            MouseArea {
              id: folderArea
              anchors.fill: parent
              hoverEnabled: true
              cursorShape: Qt.PointingHandCursor
              onPositionChanged: function(mouse) {
                if (root.pointerMoved(folderArea, mouse)) {
                  root.folderMoved = true
                  root.folderIndex = folderRow.index
                }
              }
              onClicked: root.chooseFolder(folderRow.modelData)
            }
          }
        }

        Text {
          x: Style.space(16)
          width: parent.width - Style.space(32)
          visible: root.picking && text !== ""
          text: folderProc.running && root.folders.length === 0 ? "Reading folders…"
            : (root.folderError !== "" ? root.folderError
            : (root.moreFolders > 0 ? "+ " + root.moreFolders + " older folders not shown" : ""))
          textFormat: Text.PlainText
          wrapMode: Text.WordWrap
          color: root.dimmed
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
        }

        // ---- Model rows.
        ListView {
          id: modelList
          visible: !root.picking && !root.adding
          width: parent.width
          height: visible ? Math.min(contentHeight, Style.space(520)) : 0
          clip: true
          spacing: Style.space(2)
          boundsBehavior: Flickable.StopAtBounds
          model: root.models

          delegate: Rectangle {
            id: row
            required property var modelData
            required property int index
            readonly property bool current: index === root.selectedIndex
            readonly property string warning: String(modelData.warning || "")
            readonly property bool asking: root.removing !== "" && String(modelData.name) === root.removing

            width: modelList.width
            height: rowContent.implicitHeight + Style.space(16)
            radius: Style.cornerRadius
            color: (current || rowArea.containsMouse) ? root.rowFill : "transparent"

            RowMark { visible: row.current }

            // Under the content, so the buttons in a row get their own clicks.
            MouseArea {
              id: rowArea
              anchors.fill: parent
              hoverEnabled: true
              cursorShape: Qt.PointingHandCursor
              onPositionChanged: function(mouse) {
                if (root.pointerMoved(rowArea, mouse)) root.selectedIndex = row.index
              }
              onClicked: {
                if (root.removing !== "") root.keepModel()
                else if (root.settled()) root.launch(row.modelData)
              }
            }

            PanelActionButton {
              anchors.right: parent.right
              anchors.rightMargin: Style.space(10)
              y: Style.space(4)
              visible: row.current && !row.asking
              iconText: "\u{F01B4}"
              tooltipText: "Remove"
              foreground: root.dimmed
              hoverColor: root.bar ? root.bar.urgent : Commons.Color.urgent
              fontFamily: root.fontFamily
              onClicked: root.askRemove(row.modelData)
            }

            Column {
              id: rowContent
              anchors.left: parent.left
              anchors.leftMargin: Style.space(16)
              anchors.right: parent.right
              anchors.rightMargin: Style.space(16)
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(3)

              Row {
                width: parent.width
                spacing: Style.space(8)

                Text {
                  width: Math.min(implicitWidth, parent.width - Style.space(110))
                  text: String(row.modelData.name || "")
                  textFormat: Text.PlainText
                  elide: Text.ElideMiddle
                  color: row.current ? Commons.Color.accent : (row.modelData.ready === true ? root.fg : root.dimmed)
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                  font.bold: true
                }

                Text {
                  anchors.verticalCenter: parent.verticalCenter
                  visible: row.modelData.loaded === true
                  text: "in memory"
                  textFormat: Text.PlainText
                  color: Commons.Color.accent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }
              }

              Text {
                width: parent.width
                visible: text !== ""
                text: String(row.modelData.description || "")
                textFormat: Text.PlainText
                wrapMode: Text.WordWrap
                maximumLineCount: row.current ? 4 : 2
                elide: Text.ElideRight
                color: root.dimmed
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
              }

              Facts {
                width: parent.width
                owner: root
                line: String(row.modelData.facts || "")
              }

              Text {
                width: parent.width
                visible: row.warning !== ""
                text: "⚠ " + row.warning
                textFormat: Text.PlainText
                wrapMode: Text.WordWrap
                color: root.bar ? root.bar.urgent : Commons.Color.urgent
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
              }

              Item {
                visible: row.asking
                width: parent.width
                height: visible ? Math.max(removeText.implicitHeight, removeButtons.implicitHeight) : 0

                Text {
                  id: removeText
                  anchors.left: parent.left
                  anchors.right: removeButtons.left
                  anchors.rightMargin: Style.space(8)
                  anchors.verticalCenter: parent.verticalCenter
                  text: "Remove this model? " + String(row.modelData.removeNote || "")
                  textFormat: Text.PlainText
                  wrapMode: Text.WordWrap
                  color: root.bar ? root.bar.urgent : Commons.Color.urgent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                }

                Row {
                  id: removeButtons
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  spacing: Style.space(6)

                  Button {
                    text: "Keep"
                    bordered: true
                    foreground: root.fg
                    fontFamily: root.fontFamily
                    fontSize: Style.font.caption
                    onClicked: root.keepModel()
                  }

                  Button {
                    text: "Remove"
                    bordered: true
                    foreground: root.bar ? root.bar.urgent : Commons.Color.urgent
                    fontFamily: root.fontFamily
                    fontSize: Style.font.caption
                    onClicked: root.edit(["remove", root.removing])
                  }
                }
              }
            }
          }
        }

        // ---- Empty, error and launch messages.
        Text {
          x: Style.space(16)
          width: parent.width - Style.space(32)
          visible: !root.picking && !root.adding && text !== ""
          text: root.loading && root.models.length === 0 ? "Reading models…"
            : (root.error !== "" ? root.error
            : (root.models.length === 0 ? "No local models yet. Press a to add one." : ""))
          textFormat: Text.PlainText
          wrapMode: Text.WordWrap
          color: root.dimmed
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
        }

        Text {
          x: Style.space(16)
          width: parent.width - Style.space(32)
          visible: !root.picking && !root.adding && root.launchError !== ""
          text: root.launchError
          textFormat: Text.PlainText
          wrapMode: Text.WordWrap
          color: root.bar ? root.bar.urgent : Commons.Color.urgent
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
        }

        PanelSeparator { width: parent.width }

        Item {
          width: parent.width
          height: footer.implicitHeight + Style.space(14)

          Text {
            id: footer
            anchors.left: parent.left
            anchors.leftMargin: Style.space(16)
            anchors.right: parent.right
            anchors.rightMargin: Style.space(16)
            anchors.verticalCenter: parent.verticalCenter
            text: root.adding ? (root.matches.length > 0 && root.family === "" ? "↵ versions · ↑↓ move · esc back"
                : (root.family !== "" ? "↵ download · ↑↓ move · esc back" : "↵ download · esc back"))
              : (root.removing !== "" ? "↵ remove · esc keep"
              : (root.picking ? "↵ choose · ↑↓ move · esc back"
              : "↵ opencode · a add · x remove · f folder · r refresh · esc"))
            textFormat: Text.PlainText
            elide: Text.ElideMiddle
            color: root.dimmed
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }
        }
      }
    }
  }
}
