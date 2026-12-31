// Only launched in a temporary working directory by check_group.py.
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { pathToFileURL } from "node:url";
import { resolve, join } from "node:path";
import { createInterface } from "node:readline";
import { randomUUID } from "node:crypto";
import { Socket } from "node:net";

// Wait for the parent to contain this process before any Halo imports or cluster startup.
const lines = createInterface({ input: process.stdin });
const input = lines[Symbol.asyncIterator]();
assert(JSON.parse((await input.next()).value).start === true);
const root = resolve(process.argv[2]);
assert(process.env.GROUP_TMP === resolve(".") && root !== resolve("."));
const load = (name: string) => import(pathToFileURL(join(root, name)).href);
const connect = Socket.prototype.connect;
Socket.prototype.connect = function (...args: any[]) {
  const opts = Array.isArray(args[0]) ? args[0][0] : args[0];
  assert.equal(opts?.host ?? args[1], "127.0.0.1");
  return Reflect.apply(connect, this, args);
};
globalThis.fetch = async () => {
  throw Error("network disabled");
};
process.env.WB_ROOM_ENABLED = "true";
const { cluster, port, postgresBin } = await load("ops/postgres.ts");
process.env.WB_PG_BIN = resolve(
  postgresBin(process.platform, process.arch, undefined, root).postgres,
  "..",
);
const { Store } = await load("packages/db/store.ts");
const { demoState } = await load("ops/seed.ts");
const { application } = await load("apps/server/http.ts");
const { roomBridge } = await load("apps/worker/room-bridge.ts");
const env = {
  FEISHU_APP_ID: "cli_1111111111111111",
  FEISHU_APP_SECRET: "fake",
  FEISHU_ID_FIELD: "user_id",
  WB_ROOM_TENANT_KEY: "test",
  WB_ROOM_CHAT_IDS: "oc_test",
  WB_ROOM_BOT_OPEN_ID: "ou_bot",
  WB_ROOM_ENABLED: "true",
  WB_ROOM_EXCLUSIVE: "true",
  WB_ROOM_AGENTS_V2: "true",
};
let db: any, app: any, bridge: any, dispatcher: any;
let ids = ["dev", "qa"],
  attempts = 0,
  lose = false;
const screen = new Map<string, string>();
const pg = await cluster("test-group");
const reply = (data: object) => console.log("LAB " + JSON.stringify(data));
try {
  const url = await pg.database("wb_run_" + Date.now());
  assert.equal(new URL(url).hostname, "127.0.0.1");
  db = new Store(url, "lab-" + randomUUID(), {});
  await db.migrate();
  const state = demoState();
  state.policies.system.lastSync = Date.now();
  await db.init(state);
  const n = await port();
  const origin = "http://127.0.0.1:" + n;
  app = await application({ db, origin, demo: true });
  await app.listen({ host: "127.0.0.1", port: n });
  bridge = roomBridge(db, "https://group.invalid", "feishu", {
    env,
    makeWS(params: any) {
      return {
        async start({ eventDispatcher }: any) {
          dispatcher = eventDispatcher;
          params.onReady?.();
        },
        close() {},
      };
    },
    async call(_: string, body: any) {
      const ok = (data: object) => Response.json({ code: 0, data });
      if (!body)
        return ok({
          items: ids.map((member_id) => ({
            member_id,
            member_id_type: "user_id",
          })),
          has_more: false,
        });
      assert.equal(body.receive_id, "oc_test");
      attempts++;
      const text = JSON.parse(body.content).text;
      if (screen.has(body.uuid)) assert.equal(screen.get(body.uuid), text);
      screen.set(body.uuid, text);
      if (lose) {
        lose = false;
        throw Error("lost receipt");
      }
      return ok({ message_id: "receipt-" + body.uuid });
    },
  });
  await bridge.tick();
  assert(dispatcher);

  reply({ origin });
  for await (const line of input) {
    if (JSON.parse(line).hang)
      await new Promise(() => setInterval(() => {}, 1000));
    const {
      text,
      uid = "dev",
      chat = "oc_test",
      type = "group",
      id = randomUUID(),
      members,
      lost,
    } = JSON.parse(line);
    if (members) ids = members;
    if (lost) lose = true;
    if (text)
      await dispatcher.invoke(
        {
          schema: "2.0",
          header: {
            event_type: "im.message.receive_v1",
            app_id: env.FEISHU_APP_ID,
            tenant_key: "test",
            event_id: randomUUID(),
          },
          event: {
            sender: {
              sender_type: uid === "bot" ? "app" : "user",
              sender_id: { user_id: uid },
            },
            message: {
              chat_type: type,
              chat_id: chat,
              message_type: "text",
              message_id: id,
              create_time: String(Date.now()),
              content: JSON.stringify({ text: "@_user_1 " + text }),
              mentions: [{ key: "@_user_1", id: { open_id: "ou_bot" } }],
            },
          },
        },
        { needCheck: false },
      );
    await bridge.tick();
    const {
      rows: [snapshot],
    } = await db.pool.query(`
      SELECT (SELECT count(*)::int FROM room_job WHERE state IN ('pending','claimed')) jobs,
             (SELECT count(*)::int FROM room_outbox WHERE state='pending') outgoing,
             (SELECT count(*)::int FROM room_inbox WHERE state='pending') incoming,
             (SELECT count(*)::int FROM room_event WHERE kind='answer') answers,
             (SELECT row_to_json(r) FROM (SELECT state,revision,remaining,reopen_required FROM room
                WHERE state!='ended') r) room`);
    reply({ ...snapshot, screen: [...screen.values()], attempts });
  }
} finally {
  try {
    await bridge?.stop();
  } finally {
    try {
      await app?.close();
    } finally {
      try {
        await db?.close();
      } finally {
        pg.stop();
      }
    }
  }
  assert(!existsSync(join(pg.root, "db", "postmaster.pid")));
  reply({ closed: true });
}
