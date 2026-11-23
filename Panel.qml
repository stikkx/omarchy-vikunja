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

  // Vikunja instances: `servers` = [{ name, url, quickAddProjectId? }].
  // The legacy single `serverUrl` setting still works as a one-entry list.
  readonly property var servers: {
    var legacy = setting("serverUrl", "")
    return Model.normalizeServers(setting("servers", []), typeof legacy === "string" ? legacy : "")
  }
  readonly property bool multiServer: servers.length > 1
  readonly property string defaultServerSetting: String(setting("defaultServer", "") || "")
  // Quick-add target outside project views: `defaultServer` (name or URL),
  // else the first server.
  readonly property string defaultServer: {
    var want = defaultServerSetting.trim().toLowerCase()
    for (var i = 0; i < servers.length; i++) {
      if (want !== "" && (servers[i].name.toLowerCase() === want || servers[i].url.toLowerCase() === Model.normUrl(want).toLowerCase()))
        return servers[i].url
    }
    return servers.length > 0 ? servers[0].url : ""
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

  // Per server URL: { auth: unknown|signedIn|signedOut, username, busy,
  // loaded, error, defaultProjectId }. Always reassigned (never mutated in
  // place) so bindings see the change.
  property var serverStates: ({})
  property string statusMsg: ""
  // Tasks and projects of every server, tagged with .server and .key.
  property var projects: []
  property var tasks: []
  property var now: new Date()

  property string view: ""
  property int cursor: 0
  property string editingKey: ""
  property string confirmDeleteKey: ""
  property string confirmRemoveUrl: ""
  property bool settingsOpen: false
  property string newServerKind: "vikunja"   // type picked in the add-server form
  property string tokenServer: ""   // server whose token is being entered ("" = closed)
  property bool tokenBusy: false
  property string tokenError: ""

  // Aggregates over all servers: signedIn when any server is.
  readonly property string authState: {
    var anyUnknown = false
    for (var i = 0; i < servers.length; i++) {
      var a = stateOf(servers[i].url).auth
      if (a === "signedIn") return "signedIn"
      if (a === "unknown") anyUnknown = true
    }
    return anyUnknown ? "unknown" : "signedOut"
  }
  readonly property bool loaded: servers.some(function(s) { return root.stateOf(s.url).loaded })
  readonly property bool busy: servers.some(function(s) { return root.stateOf(s.url).busy })
  readonly property var signedOutServers: servers.filter(function(s) { return root.stateOf(s.url).auth === "signedOut" })
  readonly property string lastError: {
    var out = []
    for (var i = 0; i < servers.length; i++) {
      var e = stateOf(servers[i].url).error
      if (e) out.push(multiServer ? serverName(servers[i].url) + ": " + e : e)
    }
    return out.join("\n")
  }

  readonly property string currentView: view !== "" ? view : defaultView
  readonly property var views: Model.allViews(projects, servers)
  readonly property var projectOptions: Model.projectOptions(projects, servers)
  readonly property var visibleTasks: Model.filterTasks(tasks, currentView, now)
  readonly property var stats: Model.counts(tasks, now)
  readonly property var viewProjectId: Model.projectIdOf(currentView)
  readonly property string viewServer: Model.viewServerOf(currentView)
  readonly property bool scopedView: viewServer !== ""
  readonly property var addTarget: quickAddTarget(addField.text)
  readonly property bool editorFocused: addField.activeFocus || urlField.activeFocus || nameField.activeFocus
    || tokenField.activeFocus || (editLoader.item !== null && editLoader.item.anyFocus === true)

  function stateOf(url) {
    return serverStates[url] || { auth: "unknown", username: "", busy: false, loaded: false, error: "", defaultProjectId: 0 }
  }

  function setState(url, patch) {
    var next = Object.assign({}, serverStates)
    next[url] = Object.assign({}, stateOf(url), patch)
    serverStates = next
  }

  function serverName(url) {
    return Model.serverLabel(servers, url)
  }

  function serverConf(url) {
    for (var i = 0; i < servers.length; i++) if (servers[i].url === url) return servers[i]
    return null
  }

  function isSignedIn(url) {
    return stateOf(url).auth === "signedIn"
  }

  // Where a quick-add lands: the open project / server view, else the server
  // owning a "+Project" in the text, else the default server.
  function quickAddTarget(text) {
    if (Model.hasId(viewProjectId)) return { server: viewServer, projectId: viewProjectId }
    var server = scopedView ? viewServer : ""
    if (server === "") server = Model.routeQuickAdd(text, projects.filter(function(p) { return root.isSignedIn(p.server) }), defaultServer)
    if (server === "" || !isSignedIn(server)) {
      server = isSignedIn(defaultServer) ? defaultServer : ""
      for (var i = 0; server === "" && i < servers.length; i++) if (isSignedIn(servers[i].url)) server = servers[i].url
    }
    var conf = serverConf(server)
    var pid = conf && Model.hasId(conf.quickAddProjectId) ? conf.quickAddProjectId
      : (servers.length > 0 && server === servers[0].url && Model.hasId(quickAddProjectId) ? quickAddProjectId : stateOf(server).defaultProjectId)
    return { server: server, projectId: pid }
  }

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

  function run(cmd, server, payload, cb) {
    var p = jobComponent.createObject(root, {
      command: ["python3", "-I", helperPath(), cmd, server, "--kind=" + root.kindOf(server)],
      payload: payload ? JSON.stringify(payload) : "",
      callback: cb || null
    })
    p.running = true
  }

  function kindOf(url) {
    return Model.kindOf(root.servers, url)
  }

  function handleError(server, res) {
    if (res.auth) {
      setState(server, { auth: "signedOut", error: "" })
      dropServerData(server)
      return
    }
    setState(server, { error: res.error || "Unknown error" })
  }

  function dropServerData(server) {
    root.tasks = root.tasks.filter(function(t) { return t.server !== server })
    root.projects = root.projects.filter(function(p) { return p.server !== server })
    if (root.viewServer === server) root.view = ""
    root.clampCursor()
  }

  // -------------------------------------------------------------- actions ---

  function checkAuth() {
    // Forget state (and data) of servers that were removed from settings.
    var keep = {}, next = {}
    for (var i = 0; i < root.servers.length; i++) keep[root.servers[i].url] = true
    for (var u in root.serverStates) if (keep[u]) next[u] = root.serverStates[u]
    root.serverStates = next
    root.tasks = root.tasks.filter(function(t) { return keep[t.server] })
    root.projects = root.projects.filter(function(p) { return keep[p.server] })
    if (root.viewServer !== "" && !keep[root.viewServer]) root.view = ""
    if (root.tokenServer !== "" && !keep[root.tokenServer]) root.tokenServer = ""
    for (var j = 0; j < root.servers.length; j++) checkAuthFor(root.servers[j].url)
  }

  function checkAuthFor(server) {
    run("status", server, null, function(res) {
      if (!res.ok) { root.setState(server, { error: res.error || "" }); return }
      root.setState(server, { auth: res.signedIn ? "signedIn" : "signedOut", username: res.username || "",
                              error: res.error || "" })
      if (res.signedIn) root.refreshServer(server)
    })
  }

  function refresh() {
    for (var i = 0; i < root.servers.length; i++) refreshServer(root.servers[i].url)
  }

  function refreshServer(server) {
    var st = stateOf(server)
    if (st.auth === "signedOut" || st.busy) return
    setState(server, { busy: true })
    run("sync", server, null, function(res) {
      root.setState(server, { busy: false })
      if (!root.serverConf(server)) return   // removed while syncing
      if (!res.ok) { root.handleError(server, res); return }
      root.setState(server, { auth: "signedIn", error: "", loaded: true, defaultProjectId: res.defaultProjectId || 0 })
      root.projects = root.projects.filter(function(p) { return p.server !== server })
        .concat(Model.annotate(res.projects, server))
      root.tasks = root.tasks.filter(function(t) { return t.server !== server })
        .concat(Model.annotate(res.tasks, server))
      root.now = new Date()
      root.clampCursor()
      // A view pointing at a deleted/archived project falls back.
      if (root.viewServer === server && Model.hasId(root.viewProjectId)
          && Model.projectTitle(root.projects, server, root.viewProjectId) === "") root.view = ""
    })
  }

  function notifyTick() {
    if (!root.notifyEnabled) return
    for (var i = 0; i < root.servers.length; i++) {
      if (isSignedIn(root.servers[i].url)) notifyServer(root.servers[i].url)
    }
  }

  function notifyServer(server) {
    run("notify", server, {
      lead_minutes: root.notifyLeadMinutes,
      digest_time: root.digestTime,
      name: root.multiServer ? root.serverName(server) : ""
    }, function(res) {
      if (!res.ok && res.auth) root.handleError(server, res)
      if (res.ok && (res.fired > 0 || res.digest)) root.refreshServer(server)
    })
  }

  function openTokenPage(server) {
    var page = root.kindOf(server) === "macro"
      ? server + "/app/settings/api-keys"
      : server + "/user/settings/api-tokens"
    Quickshell.execDetached(["xdg-open", page])
  }

  function startTokenEntry(server) {
    root.tokenServer = server
    root.tokenError = ""
    Qt.callLater(function() { tokenField.forceActiveFocus() })
  }

  function closeTokenEntry() {
    tokenField.text = ""
    root.tokenServer = ""
    root.tokenError = ""
  }

  // The token goes to the helper over stdin (never argv) and the field is
  // cleared as soon as it is sent.
  function submitToken(token) {
    var server = root.tokenServer
    var t = String(token || "").trim()
    if (server === "") return
    if (t === "") { root.tokenError = "Paste a token first"; return }
    root.tokenBusy = true
    root.tokenError = ""
    run("set-token", server, { token: t }, function(res) {
      root.tokenBusy = false
      if (!res.ok) { root.tokenError = res.error || "Token check failed"; return }
      root.setState(server, { auth: "signedIn", username: res.username || "", error: "" })
      root.statusMsg = "Signed in to " + root.serverName(server) + " as " + (res.username || "?")
      statusClear.restart()
      // Move on to the next server that still needs a token, if any.
      var nextOut = root.servers.filter(function(s) { return s.url !== server && root.stateOf(s.url).auth === "signedOut" })
      if (root.authState !== "signedIn" && nextOut.length > 0) root.startTokenEntry(nextOut[0].url)
      else { root.tokenServer = ""; keyCatcher.forceActiveFocus() }
      root.refreshServer(server)
    })
  }

  function signOut(server) {
    run("logout", server, null, function() {
      root.setState(server, { auth: "signedOut", username: "", loaded: false, error: "" })
      root.dropServerData(server)
    })
  }

  function addTask(text) {
    var t = String(text || "").trim()
    if (t === "") return
    var target = quickAddTarget(t)
    if (target.server === "") { root.statusMsg = "Not signed in to any server"; statusClear.restart(); return }
    root.statusMsg = "Adding…"
    run("add", target.server, {
      text: t,
      project_id: target.projectId,
      default_due: root.quickAddDueToday ? "today" : "none",
      default_time: root.defaultDueTime
    }, function(res) {
      if (!res.ok) { root.statusMsg = ""; root.handleError(target.server, res); return }
      root.setState(target.server, { error: "" })
      var task = Model.annotate([res.task], target.server)[0]
      root.tasks = root.tasks.concat([task])
      var bits = ["Added “" + task.title + "”"]
      var due = Model.dueLabel(task, new Date())
      if (due !== "") bits.push(due)
      var pt = Model.projectTitle(root.projects, task.server, task.project_id)
      if (pt !== "") bits.push(pt)
      if (root.multiServer) bits.push(root.serverName(task.server))
      if (!Model.inView(task, root.currentView, new Date())) bits.push("(not in this view)")
      root.statusMsg = bits.join(" · ")
      statusClear.restart()
    })
  }

  function replaceTask(task) {
    var next = []
    for (var i = 0; i < root.tasks.length; i++) next.push(root.tasks[i].key === task.key ? task : root.tasks[i])
    root.tasks = next
  }

  function toggleDone(task) {
    if (!task) return
    var target = !task.done
    var optimistic = Object.assign({}, task, { done: target })
    replaceTask(optimistic)
    run("update", task.server, { id: task.id, done: target }, function(res) {
      if (!res.ok) { replaceTask(task); root.handleError(task.server, res); return }
      // Repeating tasks come back undone with a new due date.
      var saved = Model.annotate([res.task], task.server)[0]
      if (target && !saved.done) {
        root.statusMsg = "Done — next “" + saved.title + "” " + Model.dueLabel(saved, new Date())
        statusClear.restart()
      }
      replaceTask(saved)
    })
  }

  function saveEdit(task, fields) {
    var payload = Object.assign({ id: task.id, default_time: root.defaultDueTime }, fields)
    run("update", task.server, payload, function(res) {
      if (!res.ok) { root.handleError(task.server, res); return }
      root.setState(task.server, { error: "" })
      replaceTask(Model.annotate([res.task], task.server)[0])
      root.editingKey = ""
      keyCatcher.forceActiveFocus()
    })
  }

  function deleteTask(task) {
    if (!task) return
    if (root.confirmDeleteKey !== task.key) {
      root.confirmDeleteKey = task.key
      root.statusMsg = "Press x again to delete “" + task.title + "”"
      confirmReset.restart()
      return
    }
    root.confirmDeleteKey = ""
    run("delete", task.server, { id: task.id }, function(res) {
      if (!res.ok) { root.handleError(task.server, res); return }
      root.tasks = root.tasks.filter(function(t) { return t.key !== task.key })
      if (root.editingKey === task.key) root.editingKey = ""
      root.statusMsg = "Deleted “" + task.title + "”"
      statusClear.restart()
      root.clampCursor()
    })
  }

  function openTask(task) {
    var base = task ? task.server : (root.viewServer !== "" ? root.viewServer : root.defaultServer)
    if (base === "") return
    if (!task) { Quickshell.execDetached(["xdg-open", base]); return }
    var url = root.kindOf(base) === "macro" ? base + "/app/task/" + task.id : base + "/tasks/" + task.id
    Quickshell.execDetached(["xdg-open", url])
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
    root.editingKey = ""
  }

  function cycleView(dir) {
    var vs = root.views
    var idx = 0
    for (var i = 0; i < vs.length; i++) if (vs[i].value === root.currentView) idx = i
    setView(vs[(idx + dir + vs.length) % vs.length].value)
  }

  function startEdit(task) {
    if (!task) return
    root.editingKey = root.editingKey === task.key ? "" : task.key
  }

  // Writes the server list to shell.json as `servers` (migrating away from
  // the legacy single `serverUrl`).
  function persistServers(list) {
    if (!(root.bar && bar.shell && bar.shell.updateEntryInline)) {
      root.statusMsg = "Cannot save settings here — edit shell.json"
      statusClear.restart()
      return false
    }
    var payload = { id: root.moduleName }
    var s = root.settings || {}
    for (var k in s) if (k !== "serverUrl") payload[k] = s[k]
    payload.servers = list.map(function(e) {
      var o = { name: e.name, url: e.url }
      if (e.kind && e.kind !== "vikunja") o.kind = e.kind
      if (Model.hasId(e.quickAddProjectId)) o.quickAddProjectId = e.quickAddProjectId
      return o
    })
    bar.shell.updateEntryInline(root.moduleName, payload)
    return true
  }

  function addServer(name, url, kind) {
    var u = Model.normUrl(url)
    if (u === "") { root.statusMsg = "Enter the server URL"; statusClear.restart(); return false }
    if (root.serverConf(u)) { root.statusMsg = root.serverName(u) + " is already configured"; statusClear.restart(); return false }
    var k = Model.normKind(kind)
    var ok = persistServers(root.servers.concat([{ name: String(name || "").trim(), url: u, kind: k, quickAddProjectId: 0 }]))
    if (ok) Qt.callLater(function() { root.startTokenEntry(u) })
    return ok
  }

  // Two clicks, like delete. Also forgets the stored token.
  function removeServer(url) {
    if (root.confirmRemoveUrl !== url) {
      root.confirmRemoveUrl = url
      confirmReset.restart()
      return
    }
    root.confirmRemoveUrl = ""
    run("logout", url, null, null)
    persistServers(root.servers.filter(function(s) { return s.url !== url }))
  }

  function setDefaultServer(url) {
    if (!(root.bar && bar.shell && bar.shell.updateEntryInline)) return
    var payload = { id: root.moduleName }
    var s = root.settings || {}
    for (var k in s) payload[k] = s[k]
    var conf = root.serverConf(url)
    payload.defaultServer = conf && conf.name !== "" ? conf.name : url
    bar.shell.updateEntryInline(root.moduleName, payload)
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
    onTriggered: { root.confirmDeleteKey = ""; root.confirmRemoveUrl = ""; root.statusMsg = "" }
  }


  onOpenedChanged: {
    if (opened) {
      root.now = new Date()
      root.refresh()
      // Re-check servers that were signed out (a token may have been added
      // from the terminal); offer token entry when nothing is signed in.
      for (var i = 0; i < root.signedOutServers.length; i++) root.checkAuthFor(root.signedOutServers[i].url)
      if (root.authState === "signedOut" && root.signedOutServers.length > 0)
        root.startTokenEntry(root.signedOutServers[0].url)
    } else {
      root.editingKey = ""
      root.settingsOpen = false
      root.confirmRemoveUrl = ""
      root.closeTokenEntry()
    }
  }

  // Re-check auth whenever the configured server list changes.
  readonly property string serversSignature: JSON.stringify(servers.map(function(s) { return s.url }))
  onServersSignatureChanged: checkAuth()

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
      var tip = "Vikunja — " + parts.join(" · ")
      if (root.signedOutServers.length > 0)
        tip += "\nNot signed in: " + root.signedOutServers.map(function(s) { return root.serverName(s.url) }).join(", ")
      return tip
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
        if (root.editingKey !== "") root.editingKey = ""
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
              if (root.servers.length === 0) return "Add your server below"
              if (root.authState === "signedOut") return "Not signed in"
              if (!root.loaded) return root.busy ? "Loading…" : "Connecting…"
              var parts = [root.stats.due + " due today"]
              if (root.stats.overdue > 0) parts.push(root.stats.overdue + " overdue")
              parts.push(root.stats.open + " open")
              if (root.multiServer) parts.push(root.servers.length + " servers")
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
                  tooltipText: "Open in browser"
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

          // ---- signed-out servers (when something else is signed in) ------
          Repeater {
            model: root.authState === "signedIn" ? root.signedOutServers : []
            Row {
              required property var modelData
              width: column.width
              spacing: Style.space(8)
              visible: root.tokenServer !== modelData.url
              Text {
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width - signInBtn.width - parent.spacing
                textFormat: Text.PlainText
                text: root.serverName(modelData.url) + " — not signed in"
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
                elide: Text.ElideRight
              }
              Button {
                id: signInBtn
                text: "Enter token"
                foreground: root.foreground
                fontFamily: root.fontFamily
                onClicked: root.startTokenEntry(modelData.url)
              }
            }
          }

          // ---- token entry ------------------------------------------------
          Column {
            width: parent.width
            spacing: Style.space(8)
            visible: root.tokenServer !== ""

            Text {
              width: parent.width
              textFormat: Text.PlainText
              text: "Sign in to " + root.serverName(root.tokenServer)
                + (root.multiServer ? " (" + Model.hostOf(root.tokenServer) + ")" : "")
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
              font.bold: true
              elide: Text.ElideRight
            }
            Text {
              width: parent.width
              textFormat: Text.PlainText
              text: root.kindOf(root.tokenServer) === "macro"
                ? "1. Create token opens Macro → Settings → API Keys.\n2. Paste the key (mak_…) below and press Enter. It is checked, then stored in your GNOME keyring (not in shell.json)."
                : "1. Create token opens Vikunja → Settings → API Tokens. Give it permissions for projects, tasks and labels.\n2. Paste the token below and press Enter. It is checked, then stored in your GNOME keyring (not in shell.json)."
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
              placeholderText: root.kindOf(root.tokenServer) === "macro"
                ? "Paste API key (mak_…) and press Enter"
                : "Paste API token (tk_…) and press Enter"
              onAccepted: { var t = text; text = ""; root.submitToken(t) }
              Keys.onEscapePressed: function(event) {
                root.closeTokenEntry()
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
                onClicked: root.openTokenPage(root.tokenServer)
              }
              Button {
                text: "Cancel"
                foreground: root.foreground
                fontFamily: root.fontFamily
                onClicked: root.closeTokenEntry()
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
                var tg = root.addTarget
                var pt = Model.projectTitle(root.projects, tg.server, tg.projectId)
                var where = (pt !== "" ? pt : "default project")
                if (root.multiServer && tg.server !== "") where = root.serverName(tg.server) + " › " + where
                return "Add to " + where + " — tomorrow 9:00 !3 *label +project"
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
                value: root.scopedView ? "" : root.currentView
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
                value: root.scopedView ? root.currentView : ""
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
                  readonly property bool editing: root.editingKey === modelData.key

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
                        visible: text !== "" && !Model.hasId(root.viewProjectId)
                        textFormat: Text.PlainText
                        text: Model.projectTitle(root.projects, taskItem.modelData.server, taskItem.modelData.project_id)
                        color: root.dim
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                        width: Math.min(implicitWidth, Style.space(90))
                        elide: Text.ElideRight
                      }
                      // Server tag in merged views when several instances are configured.
                      Text {
                        visible: root.multiServer && !root.scopedView
                        textFormat: Text.PlainText
                        text: root.serverName(taskItem.modelData.server)
                        color: root.accent
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                        width: Math.min(implicitWidth, Style.space(70))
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
            visible: root.settingsOpen || root.servers.length === 0

            PanelSeparator { foreground: root.foreground }
            PanelSectionHeader {
              text: "SERVERS"
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            Repeater {
              model: root.servers
              Column {
                id: serverRow
                required property var modelData
                readonly property var st: root.stateOf(modelData.url)
                width: column.width
                spacing: Style.space(4)

                Text {
                  width: parent.width
                  textFormat: Text.PlainText
                  text: root.serverName(serverRow.modelData.url)
                    + (root.multiServer && serverRow.modelData.url === root.defaultServer ? "  (default)" : "")
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                  font.bold: true
                  elide: Text.ElideRight
                }
                Text {
                  width: parent.width
                  textFormat: Text.PlainText
                  text: (serverRow.modelData.kind === "macro" ? "Macro · " : "Vikunja · ")
                    + Model.hostOf(serverRow.modelData.url) + " · " + (serverRow.st.auth === "signedIn"
                    ? "signed in" + (serverRow.st.username !== "" ? " as " + serverRow.st.username : "")
                    : (serverRow.st.auth === "signedOut" ? "not signed in" : "checking…"))
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  elide: Text.ElideRight
                }
                Row {
                  spacing: Style.space(8)
                  Button {
                    text: serverRow.st.auth === "signedIn" ? "Change token" : "Enter token"
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                    onClicked: root.startTokenEntry(serverRow.modelData.url)
                  }
                  Button {
                    visible: serverRow.st.auth === "signedIn"
                    text: "Sign out"
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                    onClicked: root.signOut(serverRow.modelData.url)
                  }
                  Button {
                    visible: root.multiServer && serverRow.modelData.url !== root.defaultServer
                    text: "Make default"
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                    onClicked: root.setDefaultServer(serverRow.modelData.url)
                  }
                  Button {
                    text: root.confirmRemoveUrl === serverRow.modelData.url ? "Really remove?" : "Remove"
                    foreground: root.confirmRemoveUrl === serverRow.modelData.url ? root.urgent : root.foreground
                    fontFamily: root.fontFamily
                    onClicked: root.removeServer(serverRow.modelData.url)
                  }
                }
              }
            }

            Text {
              width: parent.width
              textFormat: Text.PlainText
              text: root.servers.length === 0 ? "Add your server:" : "Add another server:"
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }
            Row {
              spacing: Style.space(6)
              Text {
                text: "Type:"
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                anchors.verticalCenter: parent.verticalCenter
              }
              Button {
                text: "Vikunja"
                bordered: root.newServerKind === "vikunja"
                foreground: root.foreground
                fontFamily: root.fontFamily
                onClicked: root.newServerKind = "vikunja"
              }
              Button {
                text: "Macro"
                bordered: root.newServerKind === "macro"
                foreground: root.foreground
                fontFamily: root.fontFamily
                onClicked: root.newServerKind = "macro"
              }
            }
            Row {
              width: parent.width
              spacing: Style.space(8)
              TextField {
                id: nameField
                width: Style.space(110)
                placeholderText: "Name (Work)"
                Keys.onEscapePressed: function(event) { keyCatcher.forceActiveFocus(); event.accepted = true }
                onAccepted: urlField.forceActiveFocus()
              }
              TextField {
                id: urlField
                width: parent.width - nameField.width - parent.spacing
                placeholderText: root.newServerKind === "macro" ? "https://macro.example.org" : "https://vikunja.example.org"
                Keys.onEscapePressed: function(event) { keyCatcher.forceActiveFocus(); event.accepted = true }
                onAccepted: addServerBtn.clicked()
              }
            }
            Button {
              id: addServerBtn
              text: "Add server"
              bordered: true
              foreground: root.foreground
              fontFamily: root.fontFamily
              onClicked: {
                if (root.addServer(nameField.text, urlField.text, root.newServerKind)) { nameField.text = ""; urlField.text = "" }
              }
            }
            Text {
              width: parent.width
              textFormat: Text.PlainText
              text: "Notifications, digest and default due time live in Omarchy settings → bar → Vikunja Todos. Per-server quick-add project: \"quickAddProjectId\" on a server entry in shell.json."
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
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
      property string projectValue: task ? Model.projectView(task.server, task.project_id) : ""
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
        if (Model.hasId(pid) && String(pid) !== String(task.project_id)) fields.project_id = pid
        if (Object.keys(fields).length === 0) { root.editingKey = ""; keyCatcher.forceActiveFocus(); return }
        root.saveEdit(task, fields)
      }

      function cancel() {
        root.editingKey = ""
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
        // Moving tasks between servers is not supported, so only
        // the task's own server's projects are offered.
        options: editor.task ? Model.serverProjectOptions(root.projects, editor.task.server, 0) : []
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
          onClicked: { root.toggleDone(editor.task); root.editingKey = "" }
        }
        Button {
          text: root.confirmDeleteKey === (editor.task ? editor.task.key : "-") ? "Really delete?" : "Delete"
          foreground: root.confirmDeleteKey === (editor.task ? editor.task.key : "-") ? root.urgent : root.foreground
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
