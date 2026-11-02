// Model.js — pure helpers for the Vikunja widget: view filtering, sorting
// and due-date labels. Tasks arrive pre-slimmed from scripts/vikunja.py
// (due is a local ISO string or "").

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

function projectIdOf(view) {
  return view.indexOf("p:") === 0 ? parseInt(view.substring(2), 10) : 0
}

function inView(t, view, now) {
  var due = dueDate(t)
  if (view === "today") return due !== null && due <= endOfDay(now)
  if (view === "week") return due !== null && due <= endOfDay(now, 6)
  if (view === "all") return true
  var pid = projectIdOf(view)
  return pid > 0 && t.project_id === pid
}

// Dated tasks first by due date, then undated by priority, then id.
function compareTasks(a, b) {
  var da = dueDate(a), db = dueDate(b)
  if (da && db && da.getTime() !== db.getTime()) return da - db
  if (da && !db) return -1
  if (!da && db) return 1
  if (a.priority !== b.priority) return b.priority - a.priority
  return a.id - b.id
}

function filterTasks(tasks, view, now) {
  var out = []
  for (var i = 0; i < tasks.length; i++) {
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

function projectTitle(projects, id) {
  for (var i = 0; i < projects.length; i++) {
    if (projects[i].id === id) return projects[i].title
  }
  return ""
}

// Projects in tree order with nested titles indented for the dropdown.
function projectOptions(projects) {
  var byParent = {}
  for (var i = 0; i < projects.length; i++) {
    var p = projects[i]
    var key = String(p.parent_project_id || 0)
    if (!byParent[key]) byParent[key] = []
    byParent[key].push(p)
  }
  var out = []
  function walk(parent, depth) {
    var kids = byParent[String(parent)] || []
    kids.sort(function(a, b) { return (a.position - b.position) || a.title.localeCompare(b.title) })
    for (var j = 0; j < kids.length; j++) {
      out.push({ value: "p:" + kids[j].id, label: (depth > 0 ? "  ".repeat(depth) + "› " : "") + kids[j].title, id: kids[j].id })
      walk(kids[j].id, depth + 1)
    }
  }
  walk(0, 0)
  // Orphans (parent archived / not visible) at the end.
  var seen = {}
  for (var k = 0; k < out.length; k++) seen[out[k].id] = true
  for (var m = 0; m < projects.length; m++) {
    if (!seen[projects[m].id]) out.push({ value: "p:" + projects[m].id, label: projects[m].title, id: projects[m].id })
  }
  return out
}

function allViews(projects) {
  return VIRTUAL_VIEWS.concat(projectOptions(projects))
}
