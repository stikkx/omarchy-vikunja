// Model.js — pure helpers for the Vikunja widget: view filtering, sorting
// and due-date labels. Tasks arrive pre-slimmed from scripts/vikunja.py
// (due is a local ISO string or "").
//
// Several Vikunja instances can be configured. Every task and project is
// tagged with its `server` (normalised base URL) by annotate(); ids are only
// unique per server, so rows are identified by `key` = "<id>@<server>" and
// project views are "p:<id>@<server>". A whole-server view is "s:<server>".

.pragma library

var VIRTUAL_VIEWS = [
  { value: "today", label: "Today" },
  { value: "week", label: "Week" },
  { value: "all", label: "All" }
]

function dueDate(t) {
  if (!t || !t.due) return null
  var d = new Date(t.due)
  return isNaN(d.getTime()) ? null : d
}

function endOfDay(d, plusDays) {
  var e = new Date(d.getFullYear(), d.getMonth(), d.getDate() + (plusDays || 0), 23, 59, 59, 999)
  return e
}

function startOfDay(d) {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate())
}

// ------------------------------------------------------------- servers ---

function normUrl(u) {
  var s = String(u || "").trim().replace(/\/+$/, "")
  if (s !== "" && !/^https?:\/\//.test(s)) s = "https://" + s
  return s
}

function hostOf(url) {
  return String(url || "").replace(/^https?:\/\//, "")
}

// Server types the helper understands: "vikunja" (Vikunja REST) or "macro"
// (a self-hosted Macro workspace; its API lives under <server>/dss).
var KINDS = ["vikunja", "macro"]

function normKind(k) {
  var s = String(k || "").trim().toLowerCase()
  return KINDS.indexOf(s) >= 0 ? s : "vikunja"
}

// Settings → [{ name, url, kind, quickAddProjectId }]. Falls back to the
// legacy single `serverUrl` setting; drops blanks and duplicate URLs.
function normalizeServers(list, legacyUrl) {
  var src = Array.isArray(list) && list.length > 0 ? list : (legacyUrl ? [{ url: legacyUrl }] : [])
  var out = [], seen = {}
  for (var i = 0; i < src.length; i++) {
    var e = src[i]
    if (typeof e === "string") e = { url: e }
    if (!e) continue
    var url = normUrl(e.url)
    if (url === "" || seen[url]) continue
    seen[url] = true
    var qa = parseInt(e.quickAddProjectId, 10)
    var qid = (isFinite(qa) && qa > 0) ? qa
            : (typeof e.quickAddProjectId === "string" && e.quickAddProjectId.trim() !== "" && isNaN(qa)
               ? e.quickAddProjectId.trim() : 0)
    out.push({ name: String(e.name || "").trim(), url: url, kind: normKind(e.kind),
               quickAddProjectId: qid })
  }
  return out
}

function kindOf(servers, url) {
  for (var i = 0; i < servers.length; i++) if (servers[i].url === url) return servers[i].kind
  return "vikunja"
}

// A project id can be a Vikunja number or a Macro UUID string; "0"/"" mean none.
function hasId(v) {
  return v !== 0 && v !== "" && v !== null && v !== undefined
}

function sameId(a, b) {
  return String(a) === String(b)
}

function serverLabel(servers, url) {
  for (var i = 0; i < servers.length; i++) {
    if (servers[i].url === url) return servers[i].name !== "" ? servers[i].name : hostOf(url)
  }
  return hostOf(url)
}

// Copies helper results and tags them with their server.
function annotate(items, server) {
  var out = []
  for (var i = 0; i < (items || []).length; i++) {
    var o = Object.assign({}, items[i])
    o.server = server
    o.key = o.id + "@" + server
    out.push(o)
  }
  return out
}

// ---------------------------------------------------------------- views ---

function projectView(server, id) {
  return "p:" + id + "@" + server
}

// Project id encoded in a "p:<id>@<server>" view. Numbers stay numbers
// (Vikunja), UUID strings stay strings (Macro); 0 means "not a project view".
function projectIdOf(view) {
  var s = String(view)
  if (s.indexOf("p:") !== 0) return 0
  s = s.substring(2)
  var at = s.indexOf("@")
  if (at > 0) s = s.substring(0, at)
  var n = parseInt(s, 10)
  return (!isNaN(n) && String(n) === s) ? n : s
}

// Server a view is scoped to ("" for Today/Week/All).
function viewServerOf(view) {
  view = String(view)
  if (view.indexOf("s:") === 0) return view.substring(2)
  if (view.indexOf("p:") === 0) {
    var at = view.indexOf("@")
    return at > 0 ? view.substring(at + 1) : ""
  }
  return ""
}

function inView(t, view, now) {
  var due = dueDate(t)
  if (view === "today") return due !== null && due <= endOfDay(now)
  if (view === "week") return due !== null && due <= endOfDay(now, 6)
  if (view === "all") return true
  var srv = viewServerOf(view)
  if (srv === "" || t.server !== srv) return false
  if (view.indexOf("s:") === 0) return true
  var pid = projectIdOf(view)
  return hasId(pid) && sameId(t.project_id, pid)
}

// Dated tasks first by due date, then undated by priority, then id.
function compareTasks(a, b) {
  var da = dueDate(a), db = dueDate(b)
  if (da && db && da.getTime() !== db.getTime()) return da - db
  if (da && !db) return -1
  if (!da && db) return 1
  if (a.priority !== b.priority) return b.priority - a.priority
  if (a.server !== b.server) return a.server < b.server ? -1 : 1
  return a.id - b.id
}

// Completed tasks are hidden; dated tasks first by due date, then undated by
// priority, then id.
function filterTasks(tasks, view, now) {
  var out = []
  for (var i = 0; i < tasks.length; i++) {
    if (tasks[i].done) continue
    if (inView(tasks[i], view, now)) out.push(tasks[i])
  }
  out.sort(compareTasks)
  return out
}

function counts(tasks, now) {
  var eod = endOfDay(now)
  var c = { open: 0, due: 0, overdue: 0 }
  for (var i = 0; i < tasks.length; i++) {
    var t = tasks[i]
    if (t.done) continue
    c.open++
    var d = dueDate(t)
    if (!d) continue
    if (d <= eod) c.due++
    if (d < now) c.overdue++
  }
  return c
}

function isOverdue(t, now) {
  var d = dueDate(t)
  return d !== null && !t.done && d < now
}

// Short, glanceable due label: "14:00", "Tmrw 09:00", "Fri 17:00",
// "3 Nov", "2d late".
function dueLabel(t, now) {
  var d = dueDate(t)
  if (!d) return ""
  var time = Qt.formatDateTime(d, "HH:mm")
  var dayDiff = Math.round((startOfDay(d) - startOfDay(now)) / 86400000)
  if (d < now && !t.done) {
    var mins = Math.round((now - d) / 60000)
    if (mins < 60) return mins + "m late"
    if (mins < 1440) return Math.round(mins / 60) + "h late"
    return Math.round(mins / 1440) + "d late"
  }
  if (dayDiff === 0) return time
  if (dayDiff === 1) return "Tmrw " + time
  if (dayDiff > 1 && dayDiff < 7) return Qt.formatDateTime(d, "ddd") + " " + time
  if (d.getFullYear() === now.getFullYear()) return Qt.formatDateTime(d, "d MMM")
  return Qt.formatDateTime(d, "d MMM yyyy")
}

// Value the edit form prefills; the helper's parser reads it back.
function dueEditText(t) {
  var d = dueDate(t)
  return d ? Qt.formatDateTime(d, "yyyy-MM-dd HH:mm") : ""
}

function repeatLabel(t) {
  if (t.repeat_mode === 1) return "monthly"
  var s = t.repeat_after || 0
  if (s <= 0) return ""
  if (s % 604800 === 0) return s === 604800 ? "weekly" : "every " + (s / 604800) + "w"
  if (s % 86400 === 0) return s === 86400 ? "daily" : "every " + (s / 86400) + "d"
  if (s % 3600 === 0) return "every " + (s / 3600) + "h"
  return "repeats"
}

function projectTitle(projects, server, id) {
  for (var i = 0; i < projects.length; i++) {
    if (projects[i].server === server && sameId(projects[i].id, id)) return projects[i].title
  }
  return ""
}

// One server's projects in tree order, nested titles indented.
function serverProjectOptions(projects, server, baseDepth) {
  var byParent = {}, mine = []
  for (var i = 0; i < projects.length; i++) {
    var p = projects[i]
    if (p.server !== server) continue
    mine.push(p)
    var key = String(p.parent_project_id || 0)
    if (!byParent[key]) byParent[key] = []
    byParent[key].push(p)
  }
  var out = []
  function opt(p, depth) {
    return { value: projectView(server, p.id), label: (depth > 0 ? "  ".repeat(depth) + "› " : "") + p.title, id: p.id }
  }
  function walk(parent, depth) {
    var kids = byParent[String(parent)] || []
    kids.sort(function(a, b) { return (a.position - b.position) || a.title.localeCompare(b.title) })
    for (var j = 0; j < kids.length; j++) {
      out.push(opt(kids[j], depth))
      walk(kids[j].id, depth + 1)
    }
  }
  walk(0, baseDepth || 0)
  // Orphans (parent archived / not visible) at the end.
  var seen = {}
  for (var k = 0; k < out.length; k++) seen[out[k].id] = true
  for (var m = 0; m < mine.length; m++) {
    if (!seen[mine[m].id]) out.push(opt(mine[m], baseDepth || 0))
  }
  return out
}

// Dropdown options for all servers. With more than one server each group
// starts with a whole-server entry ("s:<url>") named after the server.
function projectOptions(projects, servers) {
  if (servers.length <= 1) return servers.length === 1 ? serverProjectOptions(projects, servers[0].url, 0) : []
  var out = []
  for (var i = 0; i < servers.length; i++) {
    out.push({ value: "s:" + servers[i].url, label: "▪ " + serverLabel(servers, servers[i].url) + " (all)" })
    out = out.concat(serverProjectOptions(projects, servers[i].url, 1))
  }
  return out
}

function allViews(projects, servers) {
  return VIRTUAL_VIEWS.concat(projectOptions(projects, servers))
}

// Which server a quick-add goes to when its text names a "+Project":
// exact title matches beat prefix matches (like the helper's parser), and
// among equals the preferred server wins. Returns "" when nothing matches.
function routeQuickAdd(text, projects, preferredServer) {
  var m = /(?:^|\s)\+(?:"([^"]+)"|(\S+))/.exec(String(text || ""))
  if (!m) return ""
  var name = (m[1] || m[2]).toLowerCase()
  var exact = [], prefix = []
  for (var i = 0; i < projects.length; i++) {
    var t = String(projects[i].title || "").toLowerCase()
    if (t === name) exact.push(projects[i])
    else if (t.indexOf(name) === 0) prefix.push(projects[i])
  }
  var hits = exact.length > 0 ? exact : prefix
  if (hits.length === 0) return ""
  for (var j = 0; j < hits.length; j++) if (hits[j].server === preferredServer) return preferredServer
  return hits[0].server
}
