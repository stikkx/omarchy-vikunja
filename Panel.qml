import QtQuick
import QtQuick.Controls
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Ui
import "Model.js" as Model

// Vikunja todo widget.
//
// Bar: a tasks glyph with a badge (due today / open count), tinted urgent
// while anything is overdue. Panel: Today / Week / All / per-project views,
// a quick-add field with Vikunja-style date magic, a keyboard-driven task
// list, and inline editing (title, due, priority, project, description).
//
// All network, auth and notification work lives in scripts/vikunja.py; the
// API token sits in the GNOME keyring and never passes through QML, argv or
// shell.json. Notifications (with Done / Snooze / Open actions) are fired by
// the helper on a one-minute poll so they keep working while the panel is
// closed.
Panel {
  id: root
  moduleName: "stikkx.vikunja"
  ipcTarget: "stikkx.vikunja"
  manageIpc: false

  // ------------------------------------------------------------ settings ---

  readonly property string serverUrl: {
    var v = setting("serverUrl", "")
    return (typeof v === "string" && v !== "") ? v.replace(/\/+$/, "") : ""
  }
  readonly property int refreshIntervalSec: clampInt(setting("refreshIntervalSec", 120), 30, 3600, 120)
  readonly property string defaultView: String(setting("defaultView", "today") || "today")
  readonly property int quickAddProjectId: clampInt(setting("quickAddProjectId", 0), 0, 100000000, 0)
  readonly property bool quickAddDueToday: setting("quickAddDueToday", true) !== false
  readonly property string defaultDueTime: String(setting("defaultDueTime", "17:00") || "17:00")
  readonly property bool notifyEnabled: setting("notify", true) !== false
  readonly property int notifyLeadMinutes: clampInt(setting("notifyLeadMinutes", 15), 0, 1440, 15)
  readonly property string digestTime: String(setting("digestTime", "08:30") || "")
  readonly property string badgeMode: String(setting("badge", "due") || "due")

  function clampInt(v, lo, hi, fallback) {
    var n = parseInt(v, 10)
    return isFinite(n) ? Math.min(hi, Math.max(lo, n)) : fallback
  }

  // --------------------------------------------------------------- state ---

  property string authState: "unknown"   // unknown | signedIn | signedOut
  property string username: ""
  property bool busy: false
  property bool loaded: false
  property string lastError: ""
  property string statusMsg: ""
  property var projects: []
  property var tasks: []
  property int vikunjaDefaultProjectId: 0
  property var now: new Date()

  property string view: ""
  property int cursor: 0
  property int editingId: 0
  property int confirmDeleteId: 0
  property bool settingsOpen: false
  property bool tokenEntryOpen: false
  property bool tokenBusy: false
  property string tokenError: ""

  readonly property string currentView: view !== "" ? view : defaultView
  readonly property var views: Model.allViews(projects)
  readonly property var projectOptions: Model.projectOptions(projects)
  readonly property var visibleTasks: Model.filterTasks(tasks, currentView, now)
  readonly property var stats: Model.counts(tasks, now)
  readonly property int viewProjectId: Model.projectIdOf(currentView)
  readonly property int addTargetProjectId: viewProjectId > 0 ? viewProjectId
    : (quickAddProjectId > 0 ? quickAddProjectId : vikunjaDefaultProjectId)
  readonly property bool editorFocused: addField.activeFocus || urlField.activeFocus || tokenField.activeFocus
    || (editLoader.item !== null && editLoader.item.anyFocus === true)

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  readonly property color foreground: bar ? bar.foreground : Color.foreground
  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property color urgent: bar ? bar.urgent : Color.urgent
  readonly property color accent: Color.accent
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family

  readonly property int badgeCount: badgeMode === "open" ? stats.open : (badgeMode === "due" ? stats.due : 0)

  // Nerd Font glyphs (Font Awesome range, present in every Nerd Font).
  readonly property string glyphTasks: ""
  readonly property string glyphOpen: ""
  readonly property string glyphDone: ""
  readonly property string glyphRepeat: ""

  // ------------------------------------------------------------- helper ---

  function helperPath() {
    var u = Qt.resolvedUrl("scripts/vikunja.py").toString()
    if (u.indexOf("file://") === 0) u = u.substring(7)
    return decodeURIComponent(u)
  }

  // One short-lived Process per call so sync, notify and edits never block
  // each other. The helper always prints a single JSON object and exits 0.
  Component {
    id: jobComponent
    Process {
      id: job
      property var callback: null
      property string payload: ""
      stdinEnabled: payload !== ""
      onStarted: {
        if (payload !== "") write(payload + "\n")
      }
      stdout: StdioCollector {
        waitForEnd: true
        onStreamFinished: {
          var res
          try {
            res = JSON.parse(String(text).trim().split("\n").pop())
          } catch (e) {
            res = { ok: false, error: "helper failed: " + (String(text).trim() || "no output") }
          }
          if (job.callback) job.callback(res)
          job.destroy()
        }
      }
    }
  }

  function run(cmd, payload, cb) {
    var p = jobComponent.createObject(root, {
      command: ["python3", "-I", helperPath(), cmd, root.serverUrl],
      payload: payload ? JSON.stringify(payload) : "",
      callback: cb || null
    })
    p.running = true
  }

  function handleError(res) {
    if (res.auth) {
      root.authState = "signedOut"
      root.lastError = ""
      return
    }
    root.lastError = res.error || "Unknown error"
  }

  // -------------------------------------------------------------- actions ---

  function checkAuth() {
    if (root.serverUrl === "") { root.authState = "signedOut"; return }
    run("status", null, function(res) {
      if (!res.ok) { root.lastError = res.error || ""; return }
      root.authState = res.signedIn ? "signedIn" : "signedOut"
      root.username = res.username || ""
      if (res.error) root.lastError = res.error
      if (res.signedIn) root.refresh()
    })
  }

  function refresh() {
    if (root.authState === "signedOut") return
    if (root.busy) return
    root.busy = true
    run("sync", null, function(res) {
      root.busy = false
      if (!res.ok) { root.handleError(res); return }
      root.authState = "signedIn"
      root.lastError = ""
      root.projects = res.projects || []
      root.tasks = res.tasks || []
      root.vikunjaDefaultProjectId = res.defaultProjectId || 0
      root.loaded = true
      root.now = new Date()
      root.clampCursor()
      // A view pointing at a deleted/archived project falls back.
      if (root.viewProjectId > 0 && Model.projectTitle(root.projects, root.viewProjectId) === "") root.view = ""
    })
  }

  function notifyTick() {
    if (!root.notifyEnabled || root.authState !== "signedIn") return
    run("notify", { lead_minutes: root.notifyLeadMinutes, digest_time: root.digestTime }, function(res) {
      if (!res.ok && res.auth) root.authState = "signedOut"
      if (res.ok && (res.fired > 0 || res.digest)) root.refresh()
    })
  }

  function openTokenPage() {
    Quickshell.execDetached(["xdg-open", root.serverUrl + "/user/settings/api-tokens"])
  }

  // The token goes to the helper over stdin (never argv) and the field is
  // cleared as soon as it is sent.
  function submitToken(token) {
    var t = String(token || "").trim()
    if (t === "") { root.tokenError = "Paste a token first"; return }
    root.tokenBusy = true
    root.tokenError = ""
    run("set-token", { token: t }, function(res) {
      root.tokenBusy = false
      if (!res.ok) { root.tokenError = res.error || "Token check failed"; return }
      root.tokenEntryOpen = false
      root.authState = "signedIn"
      root.username = res.username || ""
      root.lastError = ""
      root.statusMsg = "Signed in as " + root.username
      statusClear.restart()
      keyCatcher.forceActiveFocus()
      root.refresh()
    })
  }

  function signOut() {
    run("logout", null, function() {
      root.authState = "signedOut"
      root.tasks = []
      root.projects = []
      root.loaded = false
    })
  }

  function addTask(text) {
    var t = String(text || "").trim()
    if (t === "") return
    root.statusMsg = "Adding…"
    run("add", {
      text: t,
      project_id: root.addTargetProjectId,
      default_due: root.quickAddDueToday ? "today" : "none",
      default_time: root.defaultDueTime
    }, function(res) {
      if (!res.ok) { root.statusMsg = ""; root.handleError(res); return }
      root.lastError = ""
      var task = res.task
      root.tasks = root.tasks.concat([task])
      var bits = ["Added “" + task.title + "”"]
      var due = Model.dueLabel(task, new Date())
      if (due !== "") bits.push(due)
      var pt = Model.projectTitle(root.projects, task.project_id)
      if (pt !== "") bits.push(pt)
      if (!Model.inView(task, root.currentView, new Date())) bits.push("(not in this view)")
      root.statusMsg = bits.join(" · ")
      statusClear.restart()
    })
  }

  function replaceTask(task) {
    var next = []
    for (var i = 0; i < root.tasks.length; i++) next.push(root.tasks[i].id === task.id ? task : root.tasks[i])
    root.tasks = next
  }

  function toggleDone(task) {
    if (!task) return
    var target = !task.done
    var optimistic = Object.assign({}, task, { done: target })
    replaceTask(optimistic)
    run("update", { id: task.id, done: target }, function(res) {
      if (!res.ok) { replaceTask(task); root.handleError(res); return }
      // Repeating tasks come back undone with a new due date.
      var saved = res.task
      if (target && !saved.done) {
        root.statusMsg = "Done — next “" + saved.title + "” " + Model.dueLabel(saved, new Date())
        statusClear.restart()
      }
      replaceTask(saved)
    })
  }

  function saveEdit(task, fields) {
    var payload = Object.assign({ id: task.id, default_time: root.defaultDueTime }, fields)
    run("update", payload, function(res) {
      if (!res.ok) { root.handleError(res); return }
      root.lastError = ""
      replaceTask(res.task)
      root.editingId = 0
      keyCatcher.forceActiveFocus()
    })
  }

  function deleteTask(task) {
    if (!task) return
    if (root.confirmDeleteId !== task.id) {
      root.confirmDeleteId = task.id
      root.statusMsg = "Press x again to delete “" + task.title + "”"
      confirmReset.restart()
      return
    }
    root.confirmDeleteId = 0
    run("delete", { id: task.id }, function(res) {
      if (!res.ok) { root.handleError(res); return }
      root.tasks = root.tasks.filter(function(t) { return t.id !== task.id })
      if (root.editingId === task.id) root.editingId = 0
      root.statusMsg = "Deleted “" + task.title + "”"
      statusClear.restart()
      root.clampCursor()
    })
  }

  function openTask(task) {
    Quickshell.execDetached(["xdg-open", task ? root.serverUrl + "/tasks/" + task.id : root.serverUrl])
  }

  function cursorTask() {
    return root.cursor >= 0 && root.cursor < root.visibleTasks.length ? root.visibleTasks[root.cursor] : null
  }

  function clampCursor() {
    root.cursor = Math.max(0, Math.min(root.cursor, root.visibleTasks.length - 1))
  }

  function setView(v) {
    root.view = v
    root.cursor = 0
    root.editingId = 0
  }

  function cycleView(dir) {
    var vs = root.views
    var idx = 0
    for (var i = 0; i < vs.length; i++) if (vs[i].value === root.currentView) idx = i
    setView(vs[(idx + dir + vs.length) % vs.length].value)
  }

  function startEdit(task) {
    if (!task) return
    root.editingId = root.editingId === task.id ? 0 : task.id
  }

  function persistServerUrl(url) {
    if (!(root.bar && bar.shell && bar.shell.updateEntryInline)) return
    var payload = { id: root.moduleName }
    var s = root.settings || {}
    for (var k in s) payload[k] = s[k]
    payload.serverUrl = String(url).trim().replace(/\/+$/, "")
    bar.shell.updateEntryInline(root.moduleName, payload)
    Qt.callLater(root.checkAuth)
  }

  // --------------------------------------------------------------- timers ---

  Timer {
    interval: root.refreshIntervalSec * 1000
    running: root.authState === "signedIn"
    repeat: true
    onTriggered: root.refresh()
  }
  Timer {
    interval: 60000
    running: root.notifyEnabled && root.authState === "signedIn"
    repeat: true
    triggeredOnStart: true
    onTriggered: root.notifyTick()
  }
  Timer {
    interval: 30000
    running: true
    repeat: true
    onTriggered: root.now = new Date()
  }
  Timer {
    id: statusClear
    interval: 4000
    onTriggered: root.statusMsg = ""
  }
  Timer {
    id: confirmReset
    interval: 3000
    onTriggered: { root.confirmDeleteId = 0; root.statusMsg = "" }
  }


  onOpenedChanged: {
    if (opened) {
      root.now = new Date()
      if (root.authState === "signedIn") root.refresh()
      else if (root.authState === "signedOut") {
        root.checkAuth()
        Qt.callLater(function() { tokenField.forceActiveFocus() })
      }
    } else {
      root.editingId = 0
      root.settingsOpen = false
      root.tokenEntryOpen = false
      tokenField.text = ""
    }
  }

  onServerUrlChanged: if (root.authState !== "unknown") checkAuth()

  // ------------------------------------------------------------------ IPC ---

  IpcHandler {
    target: root.ipcTarget
    function open(): void { root.open() }
    function close(): void { root.close() }
    function show(): void { root.open() }
    function hide(): void { root.close() }
    function toggle(): void { root.toggle() }
    function refresh(): string { root.refresh(); return "ok" }
    // omarchy-shell stikkx.vikunja add "Buy milk tomorrow 9:00"
    function add(text: string): string { root.addTask(text); return "ok" }
    // Opens the panel with the quick-add field focused.
    function quickAdd(): void {
      root.open()
      Qt.callLater(function() { addField.forceActiveFocus() })
    }
  }

  // ---------------------------------------------------------- bar button ---

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.badgeCount > 0 && root.authState === "signedIn"
      ? root.glyphTasks + " " + root.badgeCount
      : root.glyphTasks
    hasVisualContent: true
    active: root.stats.overdue > 0
    dimmed: root.authState !== "signedIn"
    tooltipText: {
      if (root.authState === "signedOut") return "Vikunja — not signed in"
      if (!root.loaded) return "Vikunja"
      var parts = [root.stats.due + " due today"]
      if (root.stats.overdue > 0) parts.push(root.stats.overdue + " overdue")
      parts.push(root.stats.open + " open")
      return "Vikunja — " + parts.join(" · ")
    }
    onPressed: function(buttonCode) {
      if (buttonCode === Qt.RightButton) {
        root.open()
        Qt.callLater(function() { addField.forceActiveFocus() })
      } else {
        root.toggle()
      }
    }
  }

  // ---------------------------------------------------------------- panel ---

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(440))
    contentHeight: panel.fittedContentHeight(column.implicitHeight, Style.space(680))

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      blocked: root.editorFocused
      onMoveRequested: function(dx, dy) {
        if (dx !== 0) { root.cycleView(dx); return }
        root.cursor = Math.max(0, Math.min(root.visibleTasks.length - 1, root.cursor + dy))
        listFlickEnsureVisible()
      }
      onActivateRequested: root.toggleDone(root.cursorTask())
      onDeleteRequested: root.deleteTask(root.cursorTask())
      onTabRequested: function(dir) { addField.forceActiveFocus() }
      onCloseRequested: {
        if (root.editingId !== 0) root.editingId = 0
        else root.close()
      }
      onTextKey: function(t) {
        var k = t.toLowerCase()
        if (k === "a" || k === "n" || k === "/" || k === "i") addField.forceActiveFocus()
        else if (k === "e") root.startEdit(root.cursorTask())
        else if (k === "o") root.openTask(root.cursorTask())
        else if (k === "r") root.refresh()
        else if (k === "1") root.setView("today")
        else if (k === "2") root.setView("week")
        else if (k === "3") root.setView("all")
      }

      function listFlickEnsureVisible() {
        var row = taskRepeater.itemAt(root.cursor)
        if (!row) return
        var y = row.mapToItem(column, 0, 0).y
        if (y < panelFlick.contentY) panelFlick.contentY = y
        else if (y + row.height > panelFlick.contentY + panelFlick.height)
          panelFlick.contentY = y + row.height - panelFlick.height
      }

      Flickable {
        id: panelFlick
        anchors.fill: parent
        contentWidth: width
        contentHeight: column.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: contentHeight > height
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        Column {
          id: column
          width: panelFlick.width
          spacing: Style.space(10)

          PanelHero {
            id: hero
            width: parent.width
            title: "Todos"
            meta: {
              if (root.serverUrl === "") return "Set your Vikunja server URL below"
              if (root.authState === "signedOut") return "Not signed in to " + root.serverUrl.replace(/^https?:\/\//, "")
              if (!root.loaded) return root.busy ? "Loading…" : "Connecting…"
              var parts = [root.stats.due + " due today"]
              if (root.stats.overdue > 0) parts.push(root.stats.overdue + " overdue")
              parts.push(root.stats.open + " open")
              return parts.join(" · ")
            }
            foreground: root.foreground
            fontFamily: root.fontFamily
            iconComponent: Component {
              Text {
                text: root.glyphTasks
                color: root.stats.overdue > 0 ? root.urgent : root.accent
                font.family: root.fontFamily
                font.pixelSize: Style.font.display
              }
            }
            trailingControl: Component {
              Row {
                spacing: Style.space(4)
                PanelActionButton {
                  iconText: ""
                  tooltipText: "Refresh (r)"
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  visible: root.authState === "signedIn"
                  onClicked: root.refresh()
                }
                PanelActionButton {
                  iconText: ""
                  tooltipText: "Open Vikunja"
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  onClicked: root.openTask(null)
                }
                PanelActionButton {
                  iconText: ""
                  tooltipText: "Settings"
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  onClicked: root.settingsOpen = !root.settingsOpen
                }
              }
            }
          }

          Text {
            width: parent.width
            visible: root.lastError !== ""
            textFormat: Text.PlainText
            text: root.lastError
            color: root.urgent
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
            wrapMode: Text.WordWrap
          }

          // ---- signed out -------------------------------------------------
          Column {
            width: parent.width
            spacing: Style.space(8)
            visible: root.authState === "signedOut" || root.tokenEntryOpen

            Text {
              width: parent.width
              textFormat: Text.PlainText
              text: "1. Create token opens Vikunja → Settings → API Tokens. Give it permissions for projects, tasks and labels.\n2. Paste the token below and press Enter. It is checked, then stored in your GNOME keyring (not in shell.json)."
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
              wrapMode: Text.WordWrap
            }
            TextField {
              id: tokenField
              width: parent.width
              password: true
              enabled: !root.tokenBusy
              placeholderText: "Paste API token (tk_…) and press Enter"
              onAccepted: { var t = text; text = ""; root.submitToken(t) }
              Keys.onEscapePressed: function(event) {
                text = ""
                root.tokenEntryOpen = false
                keyCatcher.forceActiveFocus()
                event.accepted = true
              }
            }
            Text {
              width: parent.width
              visible: root.tokenError !== "" || root.tokenBusy
              textFormat: Text.PlainText
              text: root.tokenBusy ? "Checking token…" : root.tokenError
              color: root.tokenBusy ? root.dim : root.urgent
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
              wrapMode: Text.WordWrap
            }
            Row {
              spacing: Style.space(10)
              Button {
                text: "Save token"
                bordered: true
                foreground: root.foreground
                fontFamily: root.fontFamily
                onClicked: { var t = tokenField.text; tokenField.text = ""; root.submitToken(t) }
              }
              Button {
                text: "Create token"
                foreground: root.foreground
                fontFamily: root.fontFamily
                onClicked: root.openTokenPage()
              }
              Button {
                visible: root.tokenEntryOpen && root.authState === "signedIn"
                text: "Cancel"
                foreground: root.foreground
                fontFamily: root.fontFamily
                onClicked: { tokenField.text = ""; root.tokenEntryOpen = false }
              }
            }
          }

          // ---- signed in --------------------------------------------------
          Column {
            width: parent.width
            spacing: Style.space(10)
            visible: root.authState === "signedIn"

            TextField {
              id: addField
              width: parent.width
              foreground: root.foreground
              placeholderText: {
                var pt = Model.projectTitle(root.projects, root.addTargetProjectId)
                return "Add to " + (pt !== "" ? pt : "default project") + " — tomorrow 9:00 !3 *label +project"
              }
              onAccepted: {
                root.addTask(text)
                text = ""
              }
              Keys.onEscapePressed: function(event) {
                if (text !== "") text = ""
                else keyCatcher.forceActiveFocus()
                event.accepted = true
              }
              Keys.onDownPressed: function(event) {
                keyCatcher.forceActiveFocus()
                event.accepted = true
              }
            }

            Text {
              width: parent.width
              visible: root.statusMsg !== ""
              textFormat: Text.PlainText
              text: root.statusMsg
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              elide: Text.ElideRight
            }

            Row {
              id: viewRow
              width: parent.width
              spacing: Style.space(8)

              ButtonGroup {
                id: viewGroup
                anchors.verticalCenter: parent.verticalCenter
                focusable: false
                options: Model.VIRTUAL_VIEWS
                value: root.viewProjectId > 0 ? "" : root.currentView
                foreground: root.foreground
                fontFamily: root.fontFamily
                fontSize: Style.font.bodySmall
                onChanged: function(v) { root.setView(v) }
              }

              Dropdown {
                id: projectDropdown
                width: viewRow.width - viewGroup.width - viewRow.spacing
                anchors.verticalCenter: parent.verticalCenter
                showLabel: false
                fontFamily: root.fontFamily
                options: [{ value: "", label: "Project…" }].concat(root.projectOptions)
                value: root.viewProjectId > 0 ? root.currentView : ""
                onChanged: function(v) { if (v !== "") root.setView(v) }
              }
            }

            PanelSeparator { foreground: root.foreground }

            Text {
              width: parent.width
              visible: root.loaded && root.visibleTasks.length === 0
              textFormat: Text.PlainText
              text: root.currentView === "today" ? "Nothing due today. Enjoy." : "No open tasks here."
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
            }

            Column {
              width: parent.width
              spacing: Style.space(2)

              Repeater {
                id: taskRepeater
                model: root.visibleTasks

                Column {
                  id: taskItem
                  required property var modelData
                  required property int index
                  width: parent.width
                  spacing: Style.space(4)

                  readonly property bool overdue: Model.isOverdue(modelData, root.now)
                  readonly property bool editing: root.editingId === modelData.id

                  CursorSurface {
                    width: parent.width
                    implicitHeight: Math.max(rowTitle.implicitHeight, Style.spacing.controlHeight) + Style.space(6)
                    hasCursor: root.cursor === taskItem.index
                    current: taskItem.editing
                    foreground: root.foreground

                    MouseArea {
                      anchors.fill: parent
                      hoverEnabled: true
                      acceptedButtons: Qt.LeftButton | Qt.RightButton | Qt.MiddleButton
                      cursorShape: Qt.PointingHandCursor
                      onEntered: root.cursor = taskItem.index
                      onClicked: function(mouse) {
                        root.cursor = taskItem.index
                        if (mouse.button === Qt.RightButton) root.openTask(taskItem.modelData)
                        else if (mouse.button === Qt.MiddleButton) root.toggleDone(taskItem.modelData)
                        else root.startEdit(taskItem.modelData)
                      }
                    }

                    Text {
                      id: checkGlyph
                      anchors.left: parent.left
                      anchors.leftMargin: Style.space(8)
                      anchors.verticalCenter: parent.verticalCenter
                      text: taskItem.modelData.done ? root.glyphDone : root.glyphOpen
                      color: taskItem.modelData.done ? root.accent
                        : (taskItem.modelData.priority >= 4 ? root.urgent : root.dim)
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.icon

                      MouseArea {
                        anchors.fill: parent
                        anchors.margins: -Style.space(6)
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.toggleDone(taskItem.modelData)
                      }
                    }

                    Text {
                      id: rowTitle
                      anchors.left: checkGlyph.right
                      anchors.leftMargin: Style.space(10)
                      anchors.right: rowMeta.left
                      anchors.rightMargin: Style.space(8)
                      anchors.verticalCenter: parent.verticalCenter
                      textFormat: Text.PlainText
                      text: (taskItem.modelData.priority >= 3 ? "!".repeat(Math.min(3, taskItem.modelData.priority - 2)) + " " : "")
                        + taskItem.modelData.title
                      color: taskItem.modelData.done ? root.dim : root.foreground
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.body
                      font.strikeout: taskItem.modelData.done
                      elide: Text.ElideRight
                    }

                    Row {
                      id: rowMeta
                      anchors.right: parent.right
                      anchors.rightMargin: Style.space(10)
                      anchors.verticalCenter: parent.verticalCenter
                      spacing: Style.space(8)

                      Text {
                        visible: text !== "" && root.viewProjectId === 0
                        textFormat: Text.PlainText
                        text: Model.projectTitle(root.projects, taskItem.modelData.project_id)
                        color: root.dim
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                        width: Math.min(implicitWidth, Style.space(90))
                        elide: Text.ElideRight
                      }
                      Text {
                        visible: Model.repeatLabel(taskItem.modelData) !== ""
                        text: root.glyphRepeat
                        color: root.dim
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                      }
                      Text {
                        visible: text !== ""
                        textFormat: Text.PlainText
                        text: Model.dueLabel(taskItem.modelData, root.now)
                        color: taskItem.overdue ? root.urgent : root.dim
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                        font.bold: taskItem.overdue
                      }
                    }
                  }

                  Loader {
                    width: parent.width
                    active: taskItem.editing
                    visible: active
                    sourceComponent: editorComponent
                    onLoaded: {
                      item.task = taskItem.modelData
                      editLoader.item = item
                    }
                    onActiveChanged: if (!active) editLoader.item = null
                  }
                }
              }
            }

            Text {
              width: parent.width
              visible: root.loaded
              textFormat: Text.PlainText
              text: "j/k move · space done · e edit · x delete · a add · h/l or 1/2/3 view · o open"
              color: Qt.darker(root.foreground, 2.0)
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }
          }

          // ---- settings ---------------------------------------------------
          Column {
            width: parent.width
            spacing: Style.space(8)
            visible: root.settingsOpen || root.serverUrl === ""

            PanelSeparator { foreground: root.foreground }
            PanelSectionHeader {
              text: "SETTINGS"
              foreground: root.foreground
              fontFamily: root.fontFamily
            }
            Text {
              width: parent.width
              textFormat: Text.PlainText
              text: root.authState === "signedIn"
                ? "Signed in" + (root.username !== "" ? " as " + root.username : "") + ". More options (notifications, digest, default due time) live in Omarchy settings → bar → Vikunja Todos."
                : "Server URL"
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }
            TextField {
              id: urlField
              width: parent.width
              text: root.serverUrl
              placeholderText: "https://vikunja.example.org"
              Keys.onEscapePressed: function(event) { keyCatcher.forceActiveFocus(); event.accepted = true }
              onAccepted: root.persistServerUrl(text)
            }
            Row {
              spacing: Style.space(10)
              Button {
                text: "Save URL"
                foreground: root.foreground
                fontFamily: root.fontFamily
                onClicked: root.persistServerUrl(urlField.text)
              }
              Button {
                text: root.authState === "signedIn" ? "Change token" : "Enter token"
                foreground: root.foreground
                fontFamily: root.fontFamily
                onClicked: {
                  root.tokenEntryOpen = true
                  Qt.callLater(function() { tokenField.forceActiveFocus() })
                }
              }
              Button {
                visible: root.authState === "signedIn"
                text: "Sign out"
                foreground: root.foreground
                fontFamily: root.fontFamily
                onClicked: root.signOut()
              }
            }
          }
        }
      }
    }
  }

  // Tracks the live inline editor so key routing can tell whether one of
  // its fields has focus.
  QtObject {
    id: editLoader
    property var item: null
  }

  // ------------------------------------------------------- inline editor ---

  Component {
    id: editorComponent

    Column {
      id: editor
      property var task: null
      property int priority: task ? task.priority : 0
      property string projectValue: task ? "p:" + task.project_id : ""
      readonly property bool anyFocus: titleField.activeFocus || dueField.activeFocus || descField.activeFocus
      spacing: Style.space(6)
      leftPadding: Style.space(8)
      rightPadding: Style.space(8)
      bottomPadding: Style.space(8)

      readonly property real innerWidth: width - leftPadding - rightPadding

      function save() {
        if (!task) return
        var fields = {}
        var title = titleField.text.trim()
        if (title !== "" && title !== task.title) fields.title = title
        if (dueField.text.trim() !== Model.dueEditText(task)) fields.due_text = dueField.text
        if (descField.text !== task.description) fields.description = descField.text
        if (priority !== task.priority) fields.priority = priority
        var pid = Model.projectIdOf(projectValue)
        if (pid > 0 && pid !== task.project_id) fields.project_id = pid
        if (Object.keys(fields).length === 0) { root.editingId = 0; keyCatcher.forceActiveFocus(); return }
        root.saveEdit(task, fields)
      }

      function cancel() {
        root.editingId = 0
        keyCatcher.forceActiveFocus()
      }

      Component.onCompleted: Qt.callLater(function() { titleField.forceActiveFocus() })

      TextField {
        id: titleField
        width: editor.innerWidth
        text: editor.task ? editor.task.title : ""
        placeholderText: "Title"
        onAccepted: editor.save()
        Keys.onEscapePressed: function(event) { editor.cancel(); event.accepted = true }
      }

      TextField {
        id: dueField
        width: editor.innerWidth
        text: editor.task ? Model.dueEditText(editor.task) : ""
        placeholderText: "Due — e.g. tomorrow 9:00, fri, in 2 hours, 25.10. (empty = none)"
        onAccepted: editor.save()
        Keys.onEscapePressed: function(event) { editor.cancel(); event.accepted = true }
      }

      TextField {
        id: descField
        width: editor.innerWidth
        text: editor.task ? editor.task.description.replace(/<[^>]*>/g, "") : ""
        placeholderText: "Description"
        onAccepted: editor.save()
        Keys.onEscapePressed: function(event) { editor.cancel(); event.accepted = true }
      }

      Row {
        spacing: Style.space(8)
        Text {
          anchors.verticalCenter: parent.verticalCenter
          text: "Priority"
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
        }
        ButtonGroup {
          focusable: false
          options: [
            { value: "0", label: "–" },
            { value: "1", label: "Low" },
            { value: "2", label: "Med" },
            { value: "3", label: "High" },
            { value: "4", label: "Urgent" },
            { value: "5", label: "Now" }
          ]
          value: String(editor.priority)
          foreground: root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          onChanged: function(v) { editor.priority = parseInt(v, 10) }
        }
      }

      Dropdown {
        width: editor.innerWidth
        showLabel: false
        fontFamily: root.fontFamily
        options: root.projectOptions
        value: editor.projectValue
        onChanged: function(v) { editor.projectValue = v }
      }

      Row {
        spacing: Style.space(8)
        Button {
          text: "Save"
          bordered: true
          foreground: root.foreground
          fontFamily: root.fontFamily
          onClicked: editor.save()
        }
        Button {
          text: editor.task && editor.task.done ? "Reopen" : "Done"
          foreground: root.foreground
          fontFamily: root.fontFamily
          onClicked: { root.toggleDone(editor.task); root.editingId = 0 }
        }
        Button {
          text: root.confirmDeleteId === (editor.task ? editor.task.id : -1) ? "Really delete?" : "Delete"
          foreground: root.confirmDeleteId === (editor.task ? editor.task.id : -1) ? root.urgent : root.foreground
          fontFamily: root.fontFamily
          onClicked: root.deleteTask(editor.task)
        }
        Button {
          text: "Open"
          foreground: root.foreground
          fontFamily: root.fontFamily
          onClicked: root.openTask(editor.task)
        }
      }
    }
  }

  Component.onCompleted: checkAuth()
}
