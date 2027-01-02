// Run from repository root. All service writes go to disposable worlds.
const { chromium } = require("playwright-core");
const { execFileSync, spawn } = require("node:child_process");
const fs = require("node:fs"),
  os = require("node:os"),
  path = require("node:path"),
  assert = require("node:assert/strict");
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "My World ")),
  python = process.env.PYTHON || "python3";
let server, browser, base;
async function start(root, writable = true, port = 0) {
  server = spawn(
    python,
    [
      "serve.py",
      root,
      "--port",
      String(port),
      "--quiet",
      ...(writable ? ["--writable"] : []),
    ],
    { stdio: ["ignore", "pipe", "inherit"] },
  );
  await new Promise((ok, bad) => {
    server.once("exit", () => bad(Error("server exited")));
    server.stdout.on("data", (data) => {
      const url = String(data).match(/http:\/\/127\.0\.0\.1:\d+/);
      if (url) {
        base = url[0];
        ok();
      }
    });
  });
}
async function stop() {
  if (server?.exitCode === null && !server.signalCode)
    await new Promise((resolve) => {
      server.once("exit", resolve);
      server.kill();
    });
}
const button = (p, name) =>
  p.getByRole("button", { name, exact: true }).first();
const shot = async (p, name) => {
  await p.evaluate(() => document.fonts.ready);
  await p.screenshot({ path: ".shots/studio-" + name + ".png" });
};
async function run() {
  const root = path.join(tmp, "临时 世界");
  execFileSync(python, [
    "canonlint.py",
    "init",
    "--unified",
    "--name",
    "雾海纪事",
    root,
  ]);
  await start(root);
  browser = await chromium.launch({
    executablePath: process.env.CHROMIUM || "/usr/bin/chromium",
  });
  console.log(browser.version(), os.platform(), os.arch());
  const ctx = await browser.newContext({
    viewport: { width: 1400, height: 880 },
  });
  ctx.setDefaultTimeout(7000);
  const errors = [];
  ctx.on("page", (p) => {
    p.on("pageerror", (e) => errors.push(e.message));
    p.on("request", (r) => {
      if (r.url().includes("/suggest")) errors.push("unexpected model request");
    });
  });
  const page = async () => {
    const p = await ctx.newPage();
    await p.goto(base + "/web/author/index.html");
    await p.getByText("雾海纪事", { exact: true }).first().waitFor();
    return p;
  };
  const p = await page();
  await shot(p, "home");
  const edit = p.locator("article input").first(),
    body = p.locator("textarea").first();
  async function save(p) {
    await p.keyboard.press("Control+s");
    await p.getByText("已保存", { exact: true }).first().waitFor();
  }
  await button(p, "新建人物").click();
  await edit.fill("沈灯");
  await save(p);
  const world = async () =>
    (await (await fetch(base + "/api/world")).json()).entries;
  const id = (await world())[0].id;
  await stop();
  await start(root);
  await p.goto(base + "/web/author/index.html");
  await button(p, "沈灯").click();
  assert.equal(await body.inputValue(), "");
  const quote = "冬至夜，沈灯在北港守着最后一盏灯。";
  const story =
    "    " +
    quote +
    "\n\n海雾漫上石阶，铜铃在空荡荡的廊下响了三次。她没有回头。\n\n「天亮以前，不会再有人过海了。」\n\n" +
    "她把灯芯剪短，等着远处的回信。\n\n风从群岛吹来，带着新雪、木屑和海水的味道。天色暗下来，她终于看见渡船的桅杆。\n\n".repeat(
      17,
    ) +
    "🌊末行记号  \n";
  await body.fill(story);
  await save(p);
  await p.reload();
  await button(p, "沈灯").click();
  assert.equal(await body.inputValue(), story);
  console.log(
    "PASS empty character, service restart, long text and whitespace",
  );
  async function mark(phrase, place) {
    await body.evaluate((n, q) => {
      n.focus();
      const i = n.value.indexOf(q);
      n.setSelectionRange(i, i + q.length);
    }, phrase);
    await button(p, "＋ 标注地点").click();
    await p.getByPlaceholder("时间，如冬至夜").fill("冬至夜");
    await p.getByPlaceholder("地点，如北港").fill(place);
    await button(p, "加入草稿").click();
    await save(p);
  }
  await mark(quote, "北港");
  await button(p, "新建世界背景").click();
  await edit.fill("潮汐与旧王城");
  const other = "冬至夜，沈灯在王都接过了那封信。";
  await body.fill(
    "群岛以北，冬季的潮汐会吞没整条驿路。\n\n" +
      other +
      "\n\n信封上只盖了一枚褪色的蜡印。",
  );
  await mark(other, "王都");
  await button(p, "沈灯").click();
  await button(p, "分屏").click();
  await p.locator("dialog .item").filter({ hasText: "潮汐" }).click();
  await body.evaluate((n) => (n.scrollTop = 0));
  await shot(p, "split");
  await button(p, "关闭分屏").click();
  await button(p, "设定检查").click();
  await p
    .locator(".source")
    .first()
    .waitFor()
    .catch(async (e) => {
      console.error(await p.locator("aside").innerText(), errors);
      throw e;
    });
  assert.equal(await p.locator(".source").count(), 2);
  await shot(p, "audit");
  await p.locator(".source").filter({ hasText: "北港" }).click();
  await p.waitForFunction(
    () => document.querySelector("textarea").selectionEnd > 0,
  );
  assert.equal(
    await body.evaluate((n) => n.value.slice(n.selectionStart, n.selectionEnd)),
    quote,
  );
  await button(p, "关闭检查").click();
  const q = await page();
  await button(q, "沈灯").click();
  await q.locator("textarea").fill("本地修订稿。\n\n她把信藏在了灯座下。");
  await body.fill(quote + "\n\n远处传来汽笛声。");
  await save(p);
  await q.keyboard.press("Control+s");
  await q.locator(".compare").waitFor();
  await shot(q, "conflict");
  assert.equal(
    await q.locator("textarea").inputValue(),
    "本地修订稿。\n\n她把信藏在了灯座下。",
  );
  q.once("dialog", (d) => d.accept());
  await button(q, "重载磁盘版本").click();
  assert.equal(
    await q.locator("textarea").inputValue(),
    await body.inputValue(),
  );
  await shot(q, "recovered");
  console.log(
    "PASS real claims, source selection, split, revision conflict and reload",
  );
  await button(p, "新建人物").click();
  await edit.fill("沈灯");
  await save(p);
  assert.equal((await world()).filter((e) => e.title === "沈灯").length, 2);
  await p
    .locator("#tree button")
    .filter({ hasText: id.slice(-6) })
    .click();
  await button(p, "切换明暗").click();
  await button(p, "目录").click();
  await p.setViewportSize({ width: 390, height: 780 });
  await shot(p, "dark");
  await button(p, "更多选项").click();
  await button(p, "预览与导出反馈").click();
  const download = p.waitForEvent("download");
  await p.locator("dialog a").click();
  const json = JSON.parse(
    fs.readFileSync(await (await download).path(), "utf8"),
  );
  const expected = JSON.parse(
    execFileSync(python, [
      "-c",
      'from unified.suggest import build_feedback_summary as f; import json,sys; print(json.dumps(f({},human_fit=None,app_version="0.1.0",platform=sys.argv[1])))',
      await p.evaluate(() => navigator.platform),
    ]),
  );
  assert.deepEqual(json, expected);
  await button(p, "关闭").click();
  assert.deepEqual(errors, []);
  console.log("PASS namesakes, feedback download, no suggestion traffic");
  await p.setViewportSize({ width: 1280, height: 800 });
  let release, started;
  const held = new Promise((r) => (release = r)),
    reached = new Promise((r) => (started = r));
  await p.route(
    "**/author/cards/" + id,
    async (route) => {
      const result = await route.fetch();
      started();
      await held;
      await route.fulfill({ response: result });
    },
    { times: 1 },
  );
  await body.fill("在途稿");
  await p.keyboard.press("Control+s");
  await reached;
  await body.fill("在途之后的输入");
  await button(p, "潮汐与旧王城").click();
  release();
  await p.waitForFunction(
    () => document.querySelector("article input").value === "潮汐与旧王城",
  );
  assert.ok((await body.inputValue()).includes("群岛"));
  await p
    .locator("#tree button")
    .filter({ hasText: id.slice(-6) })
    .click();
  await p.getByText("未保存", { exact: true }).waitFor();
  assert.equal(await body.inputValue(), "在途之后的输入");
  await save(p);
  for (const zoom of [1.25, 1.5]) {
    await p.setViewportSize({
      width: Math.round(1280 / zoom),
      height: Math.round(800 / zoom),
    });
    await body.fill("冬至夜 · " + zoom);
    await save(p);
    assert.ok(
      await body.evaluate((n) => n.clientWidth > 250 && n.clientHeight > 80),
    );
  }
  console.log(
    "PASS delayed real response, switching, equivalent 125/150% viewports",
  );
  await body.fill("组合输入中");
  await body.evaluate((n) =>
    n.dispatchEvent(
      new KeyboardEvent("keydown", {
        bubbles: true,
        isComposing: true,
        ctrlKey: true,
        key: "s",
      }),
    ),
  );
  assert.equal(await p.locator("article [role=status]").innerText(), "未保存");
  await ctx.setOffline(true);
  await p.keyboard.press("Control+s");
  await button(p, "核对磁盘").waitFor();
  const closed = p.waitForEvent("dialog");
  await p.close({ runBeforeUnload: true });
  const dialog = await closed;
  assert.equal(dialog.type(), "beforeunload");
  await dialog.dismiss();
  assert.equal(await body.inputValue(), "组合输入中");
  await ctx.setOffline(false);
  await button(p, "核对磁盘").click();
  await p.locator(".compare").waitFor();
  p.once("dialog", (d) => d.accept());
  await button(p, "重载磁盘版本").click();
  assert.equal(await body.inputValue(), "冬至夜 · 1.5");
  console.log(
    "PASS composition guard, offline failure, cancelled close, disk reconciliation",
  );
  const samePort = new URL(base).port;
  await stop();
  const otherRoot = path.join(tmp, "另一世界");
  fs.cpSync(root, otherRoot, { recursive: true });
  await start(otherRoot, true, samePort);
  await body.fill("绝不能跨库保存");
  await p.keyboard.press("Control+s");
  await p.locator("#toast").filter({ hasText: "服务已重启" }).waitFor();
  assert.equal(
    (await (await fetch(base + "/api/author/cards/" + id)).json()).body,
    "冬至夜 · 1.5",
  );
  assert.equal(await body.inputValue(), "绝不能跨库保存");
  await stop();
  fs.writeFileSync(
    path.join(root, "entries", "character", "bad.md"),
    "---\nid: bad\ntitle: [\n---\n坏卡",
  );
  await start(root, false);
  const r = await page();
  assert.equal(await r.getByRole("button", { name: "新建人物" }).count(), 0);
  await r.getByText(/无法读取.*bad.md/).waitFor();
  await button(r, "潮汐与旧王城").click();
  await r.locator("textarea").waitFor();
  assert.equal(await r.locator("textarea").isEditable(), false);
  await stop();
  const legacy = path.join(tmp, "旧库");
  execFileSync(python, ["canonlint.py", "init", legacy]);
  await start(legacy, false);
  const old = await ctx.newPage();
  await old.goto(base + "/web/author/index.html");
  await old.waitForURL("**/web/index.html");
  assert.equal(fs.existsSync(path.join(legacy, "world.yaml")), false);
  console.log("PASS stale session same port and ID, read-only, legacy");
  assert.deepEqual(errors, []);
}
run()
  .catch((e) => {
    console.error(e);
    process.exitCode = 1;
  })
  .finally(async () => {
    await browser?.close();
    await stop();
  });
