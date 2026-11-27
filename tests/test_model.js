// Tests for Model.js (pure helpers). Run from the plugin root:
//   node tests/test_model.js
const fs = require("fs")
const path = require("path")
const assert = require("assert")
const vm = require("vm")

const src = fs.readFileSync(path.join(__dirname, "..", "Model.js"), "utf8").replace(".pragma library", "")
const ctx = { Qt: { formatDateTime: () => "" } }
vm.createContext(ctx)
vm.runInContext(src, ctx)
const M = ctx

let failed = 0
function test(name, fn) {
  try { fn(); console.log("ok   " + name) } catch (e) { failed++; console.log("FAIL " + name + "\n     " + e.message) }
}
const eq = (a, b) => assert.deepStrictEqual(JSON.parse(JSON.stringify(a)), b)

const A = "https://vikunja.lab.example", B = "https://todo.work.example"
const servers = [{ name: "Lab", url: A, quickAddProjectId: 0 }, { name: "", url: B, quickAddProjectId: 7 }]
const projects = M.annotate([{ id: 1, title: "Inbox", parent_project_id: 0, position: 0 },
                             { id: 2, title: "Homelab", parent_project_id: 1, position: 0 }], A)
  .concat(M.annotate([{ id: 1, title: "Inbox", parent_project_id: 0, position: 0 },
                      { id: 5, title: "Home", parent_project_id: 0, position: 1 }], B))

test("normalizeServers falls back to legacy serverUrl", () => {
  eq(M.normalizeServers([], "vikunja.lab.example/"), [{ name: "", url: A, kind: "vikunja", quickAddProjectId: 0 }])
  eq(M.normalizeServers(undefined, ""), [])
})
test("normalizeServers drops blanks and duplicates, ignores legacy when list given", () => {
  eq(M.normalizeServers([{ name: " Lab ", url: A + "/" }, { url: "" }, { url: A }, B], "https://x"),
     [{ name: "Lab", url: A, kind: "vikunja", quickAddProjectId: 0 },
      { name: "", url: B, kind: "vikunja", quickAddProjectId: 0 }])
})
test("normalizeServers keeps a valid kind and drops an unknown one", () => {
  eq(M.normalizeServers([{ url: A, kind: "macro" }, { url: B, kind: "jira" }], "").map(s => s.kind),
     ["macro", "vikunja"])
})
test("kindOf defaults to vikunja", () => {
  assert.strictEqual(M.kindOf(M.normalizeServers([{ url: A, kind: "macro" }], ""), A), "macro")
  assert.strictEqual(M.kindOf(M.normalizeServers([{ url: A }], ""), A), "vikunja")
  assert.strictEqual(M.kindOf([], A), "vikunja")
})
test("project views accept UUID ids (Macro)", () => {
  const U = "0b0e6d3a-1c2b-4a5f-9e8d-7c6b5a493827"
  const v = M.projectView(A, U)
  assert.strictEqual(M.projectIdOf(v), U)
  assert.strictEqual(M.viewServerOf(v), A)
  const t = { id: 3, project_id: U, server: A, due: "" }
  assert.ok(M.inView(t, v, new Date()))
  assert.ok(!M.inView({ project_id: "other", server: A, due: "" }, v, new Date()))
})
test("hasId/sameId tolerate number and UUID ids", () => {
  assert.ok(!M.hasId(0) && !M.hasId("") && M.hasId(5) && M.hasId("uuid"))
  assert.ok(M.sameId(5, "5") && M.sameId("uuid", "uuid") && !M.sameId(5, "6"))
})
test("serverLabel uses name, else host", () => {
  assert.strictEqual(M.serverLabel(servers, A), "Lab")
  assert.strictEqual(M.serverLabel(servers, B), "todo.work.example")
})
test("annotate keys by id and server", () => {
  assert.strictEqual(projects[0].key, "1@" + A)
  assert.notStrictEqual(projects[0].key, projects[2].key)
})
test("project views are server scoped", () => {
  const now = new Date()
  const ta = { id: 9, project_id: 1, server: A, due: "" }, tb = { id: 9, project_id: 1, server: B, due: "" }
  const v = M.projectView(A, 1)
  assert.strictEqual(M.projectIdOf(v), 1)
  assert.strictEqual(M.viewServerOf(v), A)
  assert.ok(M.inView(ta, v, now)); assert.ok(!M.inView(tb, v, now))
  assert.ok(M.inView(tb, "s:" + B, now)); assert.ok(!M.inView(ta, "s:" + B, now))
  assert.ok(M.inView(ta, "all", now) && M.inView(tb, "all", now))
  assert.strictEqual(M.viewServerOf("today"), "")
})
test("projectTitle needs the server", () => {
  assert.strictEqual(M.projectTitle(projects, B, 5), "Home")
  assert.strictEqual(M.projectTitle(projects, A, 5), "")
})
test("projectOptions: single server is flat, multiple are grouped", () => {
  eq(M.projectOptions(projects, [servers[0]]).map(o => o.label), ["Inbox", "  › Homelab"])
  eq(M.projectOptions(projects, servers).map(o => o.value),
     ["s:" + A, "p:1@" + A, "p:2@" + A, "s:" + B, "p:1@" + B, "p:5@" + B])
})
test("routeQuickAdd prefers exact match, then preferred server", () => {
  assert.strictEqual(M.routeQuickAdd("buy milk", projects, A), "")
  assert.strictEqual(M.routeQuickAdd("fix nas +homelab", projects, B), A)
  assert.strictEqual(M.routeQuickAdd("x +home", projects, A), B)        // exact "Home" beats prefix "Homelab"
  assert.strictEqual(M.routeQuickAdd("x +inbox", projects, B), B)       // both exact → preferred
  assert.strictEqual(M.routeQuickAdd("x +inbox", projects, A), A)
  assert.strictEqual(M.routeQuickAdd("x +nope", projects, A), "")
})
test("filterTasks hides completed tasks", () => {
  const now = new Date()
  const due = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 12, 0, 0).toISOString()
  const tasks = [{ id: 1, server: A, due: due, done: false },
                 { id: 2, server: A, due: due, done: true }]
  eq(M.filterTasks(tasks, "all", now).map(t => t.id), [1])
  eq(M.filterTasks(tasks, "today", now).map(t => t.id), [1])
  eq(M.filterTasks(tasks, "week", now).map(t => t.id), [1])
})

if (failed) { console.log(failed + " failed"); process.exit(1) }
console.log("all passed")
