// Only launched in a temporary working directory by check_group.py and check_collaboration.py.
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { pathToFileURL } from "node:url";
import { resolve, join } from "node:path";
import { createInterface } from "node:readline";
import { createHash, randomUUID } from "node:crypto";
import { Socket } from "node:net";

// Wait for the parent to contain this process before any Halo imports or cluster startup.
const lines = createInterface({ input: process.stdin });
const input = lines[Symbol.asyncIterator]();
const first = JSON.parse((await input.next()).value);
assert(first.start === true);
// collab=false is the original M09 sandbox: no collab switch, no roomSource and
// the same call() answers byte for byte. check_collaboration.py passes true.
const collab = first.collab === true;
// Optional server profile (R01): "v1" turns agentsV2 off, "agentsV2" keeps the collab
// switch off, "collab" enables collabV1 and drops agentsV2 (existing behaviour).
const profile = first.profile ?? (collab ? "collab" : "agentsV2");
assert(
  profile === "v1" || profile === "agentsV2" || profile === "collab",
  "未知的 profile: " + profile,
);
// Halo W03 gates the agentsV2 room_list probe behind a live bridge, which only
// exists when the app is given a roomSource. collab implies a roomSource.
const roomSource = collab || profile === "collab" || first.roomSource === true;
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
delete process.env.WB_ROOM_COLLAB_V1;
delete process.env.WB_ROOM_AGENTS_V2;
if (profile === "collab") {
  process.env.WB_ROOM_COLLAB_V1 = "true";
} else if (profile === "v1") {
  process.env.WB_ROOM_AGENTS_V2 = "false";
} else {
  process.env.WB_ROOM_AGENTS_V2 = "true";
}
const { cluster, port, postgresBin } = await load("ops/postgres.ts");
process.env.WB_PG_BIN = resolve(
  postgresBin(process.platform, process.arch, undefined, root).postgres,
  "..",
);
const { Store } = await load("packages/db/store.ts");
const { demoState } = await load("ops/seed.ts");
const { application } = await load("apps/server/http.ts");
const { roomBridge } = await load("apps/worker/room-bridge.ts");
const env: Record<string, string> = {
  FEISHU_APP_ID: "cli_1111111111111111",
  FEISHU_APP_SECRET: "fake",
  FEISHU_ID_FIELD: "user_id",
  WB_ROOM_TENANT_KEY: "test",
  WB_ROOM_CHAT_IDS: "oc_test",
  WB_ROOM_BOT_OPEN_ID: "ou_bot",
  WB_ROOM_ENABLED: "true",
  WB_ROOM_EXCLUSIVE: "true",
};
if (profile === "collab") env.WB_ROOM_COLLAB_V1 = "true";
else if (profile === "v1") env.WB_ROOM_AGENTS_V2 = "false";
else env.WB_ROOM_AGENTS_V2 = "true";
let db: any, app: any, bridge: any, dispatcher: any;
let ids = ["dev", "qa"],
  attempts = 0,
  lose = false,
  botRemoved = false,
  denyDirect = false;
const screen = new Map<string, string>();
const direct: string[] = [];
const directTo: string[] = [];
let directDenied = 0;
const pg = await cluster("test-group");
const reply = (data: object) => console.log("LAB " + JSON.stringify(data));
const ok = (data: object) => Response.json({ code: 0, data });
const denied = () => Response.json({ code: 230002, msg: "denied" });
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
  // demo needs roomSource for the web /rooms routes: without it they would call
  // the real Feishu member list (and fail on the disabled network). Without a
  // roomSource there is no bridge either, so room_list answers the V1 list.
  app = await application({
    db,
    origin,
    demo: true,
    ...(roomSource
      ? {
          roomSource: {
            tenantKey: "test",
            listMembers: async (_chat: string) => [...ids],
          },
        }
      : {}),
  });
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
    // Halo main calls three different endpoints through this hook. Route by
    // path: a body alone no longer means a group send (inChat and sendDirect
    // carry or omit bodies differently).
    async call(path: string, body: any) {
      if (path.includes("/members/is_in_chat?") || path.endsWith("/is_in_chat?")) {
        assert(!body, "is_in_chat 不带请求体");
        if (botRemoved) return ok({ is_in_chat: false });
        return ok({ is_in_chat: true });
      }
      if (path.includes("/members?")) {
        assert(!body, "成员列表不带请求体");
        return ok({
          items: ids.map((member_id) => ({
            member_id,
            member_id_type: "user_id",
          })),
          has_more: false,
        });
      }
      if (path === "/open-apis/im/v1/messages?receive_id_type=user_id") {
        // Minimal private notice (B08). Never mixed into the group screen.
        assert(body && body.msg_type === "text", "私聊只发文本");
        const text = JSON.parse(body.content).text;
        if (denyDirect) {
          directDenied++;
          return denied();
        }
        assert(
          directDenied === 0,
          "私聊已被拒绝后不得再次向 user_id 发信",
        );
        direct.push(text);
        directTo.push(body.receive_id);
        return ok({ message_id: "direct-" + body.uuid });
      }
      assert.equal(
        path,
        "/open-apis/im/v1/messages?receive_id_type=chat_id",
        "未知的飞书路径 " + path,
      );
      assert(body, "群发信缺少请求体");
      assert.equal(body.receive_id, "oc_test");
      assert.equal(body.msg_type, "text");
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

  // C05 (#35): read-only report probe, only requested by check_group_reports.py.
  // It never writes, never changes a reply that did not ask for it, and never
  // returns private drafts or model input: only rows of the public report
  // tables already written by Halo's own services.
  const sha256 = (value: string) => createHash("sha256").update(value, "utf8").digest("hex");
  const reportProbe = async (focus: any) => {
    const q = async (sql: string, params: any[] = []) =>
      (await db.pool.query(sql, params)).rows;
    const reports = await q(`
      SELECT id::text AS "reportId", room::text AS "roomId", topic_id::text AS "topicId",
             owner_uid AS "ownerUid", agent_id::text AS "agentId", audience, mode, trigger,
             policy_version AS "policyVersion", state, consent,
             floor(extract(epoch FROM expires)*1000)::float8 AS "expiresAtMs"
        FROM room_report ORDER BY created_at, id`);
    const changes = await q(`
      SELECT report::text AS "reportId", count(*)::int AS "count",
             max(version)::int AS "maxVersion"
        FROM room_report_change GROUP BY report ORDER BY report`);
    const pending = await q(`
      SELECT report::text AS "reportId", kind, state, base_version AS "baseVersion"
        FROM room_report_pending ORDER BY created_at, id`);
    const outboxRows = await q(`
      SELECT id::text AS "id", report::text AS "reportId", room::text AS "roomId",
             audience, kind, phase, terminal_basis AS "terminalBasis",
             artifact_version AS "artifactVersion", policy_version AS "policyVersion",
             source_event_id AS "sourceEventId", state, attempts,
             needs_check AS "needsCheck", merged_into::text AS "mergedInto",
             manual_approval AS "manualApproval", channel, text,
             floor(extract(epoch FROM occurred_at)*1000)::float8 AS "occurredAtMs",
             floor(extract(epoch FROM delivered_at)*1000)::float8 AS "deliveredAtMs"
        FROM room_report_outbox ORDER BY created_at, id`);
    const outbox = outboxRows.map((row: any) => {
      const { text, ...rest } = row;
      return {
        ...rest,
        text,
        textLen: [...String(text)].length,
        textSha256: sha256(String(text)),
      };
    });
    const publicRows = await q(`
      SELECT report::text AS "reportId", room::text AS "roomId", audience, phase,
             terminal_basis AS "terminalBasis", round,
             artifact_version AS "artifactVersion", policy_version AS "policyVersion",
             source_event_id AS "sourceEventId",
             floor(extract(epoch FROM occurred_at)*1000)::float8 AS "occurredAtMs",
             floor(extract(epoch FROM delivered_at)*1000)::float8 AS "deliveredAtMs"
        FROM room_report_public ORDER BY report, audience`);
    const rooms = await q(`
      SELECT id::text AS "roomId", owner, state, revision, chat_id AS "chatId"
        FROM room ORDER BY revision, id`);
    const topics = await q(`
      SELECT id::text AS "topicId", room::text AS "roomId", state,
             floor(extract(epoch FROM created_at)*1000)::float8 AS "createdAtMs"
        FROM room_topic ORDER BY created_at NULLS LAST, id`);
    const roomId = focus && typeof focus.roomId === "string" ? focus.roomId : null;
    const reportId = focus && typeof focus.reportId === "string" ? focus.reportId : null;
    const keep = (row: any) =>
      (!roomId || row.roomId === roomId) && (!reportId || row.reportId === reportId);
    const probe: Record<string, any> = {
      rooms,
      topics,
      reports: reports.filter(keep),
      changes: changes.filter((row: any) => !reportId || row.reportId === reportId),
      pending: pending.filter((row: any) => !reportId || row.reportId === reportId),
      outbox: outbox.filter(keep),
      public: publicRows.filter(keep),
    };
    return probe;
  };
  const focusProbe = async (roomId: string) => {
    const { rows } = await db.pool.query(
      `SELECT
         (SELECT row_to_json(r) FROM (SELECT state, revision, reopen_required, chat_id
            FROM room WHERE id=$1) r) "room",
         (SELECT count(*)::int FROM room_job WHERE room=$1 AND state IN ('pending','claimed')) "roomJobs",
         (SELECT count(*)::int FROM room_event WHERE room=$1 AND kind='answer') "roomAnswers",
         (SELECT count(*)::int FROM room_invitation WHERE room=$1) "roomInvitations",
         (SELECT count(*)::int FROM room_outbox WHERE room=$1) "roomOutbox",
         (SELECT count(*)::int FROM room_outbox WHERE room=$1 AND state NOT IN ('delivered','cancelled')) "roomOutboxOpen",
         (SELECT count(*)::int FROM room_request WHERE room=$1) "roomRequests",
         (SELECT count(*)::int FROM room_entry_outbox o
            JOIN room_entry e ON e.tenant=o.tenant AND e.chat_id=o.chat_id
             AND e.message_id=o.inbound_message_id
           WHERE e.room_id=$1 AND o.state='pending') "roomEntryPending"`,
      [roomId],
    );
    return rows[0];
  };
  // W06 (#7): optional read-only sync probe, only requested by check_group_w06.py.
  // It never writes and never returns private draft bodies: only row facts and
  // text length / sha256 over the public sync, outbox, summary and timeline tables.
  const syncProbe = async () => {
    const q = async (sql: string, params: any[] = []) =>
      (await db.pool.query(sql, params)).rows;
    const rooms = await q(`
      SELECT id::text AS "roomId", owner, state, revision, sync_policy,
             sync_proposal, origin, chat_id AS "chatId",
             floor(extract(epoch FROM expires)*1000)::float8 AS "expiresAtMs"
        FROM room ORDER BY revision, id`);
    const outboxRows = await q(`
      SELECT id::text AS "id", room::text AS "room", revision, seq, category,
             channel, state, attempts, needs_check AS "needsCheck",
             remote_id AS "remoteId", text
        FROM room_outbox ORDER BY seq, id`);
    const outbox = outboxRows.map((row: any) => {
      const { text, ...rest } = row;
      return {
        ...rest,
        textLen: [...String(text)].length,
        textSha256: sha256(String(text)),
      };
    });
    const summaryRows = await q(`
      SELECT id::text AS "id", room::text AS "room", owner_uid AS "ownerUid",
             agent_id::text AS "agentId", state, floor_seq AS "floorSeq",
             from_seq AS "fromSeq", to_seq AS "toSeq", text
        FROM room_summary ORDER BY created_at, id`);
    const summary = summaryRows.map((row: any) => {
      const { text, ...rest } = row;
      return {
        ...rest,
        textLen: [...String(text)].length,
        textSha256: sha256(String(text)),
      };
    });
    const topics = await q(`
      SELECT id::text AS "id", room::text AS "room", title, state
        FROM room_topic ORDER BY created_at NULLS LAST, id`);
    const events = await q(`
      SELECT e.seq, e.room::text AS "room", e.topic_id::text AS "topicId",
             e.kind, e.actor, e.source, e.author_uid AS "authorUid",
             (SELECT CASE WHEN o.needs_check THEN 'uncertain' ELSE o.state END
                FROM room_outbox o
               WHERE o.tenant=e.tenant AND o.room=e.room AND o.seq=e.seq
               ORDER BY o.revision DESC, o.id DESC LIMIT 1) AS delivery
        FROM room_event e ORDER BY e.seq`);
    return { rooms, outbox, summary, topics, events };
  };
  // W06 (#7): optional expiry fixture, only when a line explicitly carries
  // {"expire": {"table": "...", "id": "..."}}. It only touches the temporary
  // isolated database of this sandbox and never runs by default.
  const expireFixture = async (spec: any) => {
    const tables: Record<string, string> = {
      device: "duet_device",
      invitation: "room_invitation",
      request: "room_request",
      room: "room",
    };
    assert(spec && typeof spec === "object", "expire 夹具缺少参数");
    const table = tables[spec.table];
    assert(table && typeof spec.id === "string" && spec.id, "未知的 expire 夹具目标");
    const result = await db.pool.query(
      `UPDATE ${table} SET expires = clock_timestamp() - interval '1 second'
        WHERE tenant=$1 AND id::text=$2`,
      [db.tenant, spec.id],
    );
    return { table: spec.table, id: spec.id, updated: result.rowCount };
  };
  // D04 (#37): read-only relay probe, only requested by check_relay_flow.py.
  // It never writes: only rows of the relay/task/lease tables already written
  // by Halo's own services inside this sandbox's temporary isolated database.
  const relayProbe = async (roomId: string | null) => {
    const q = async (sql: string, params: any[] = []) =>
      (await db.pool.query(sql, params)).rows;
    const filter = roomId ? ` AND room::text=$2` : "";
    const filter2 = roomId ? ` AND r.room::text=$2` : "";
    const args = roomId ? [db.tenant, roomId] : [db.tenant];
    return {
      rooms: await q(
        `SELECT id::text AS "roomId", state, revision, chat_id AS "chatId", origin
           FROM room ORDER BY revision, id`,
      ),
      topics: await q(
        `SELECT id::text AS "topicId", room::text AS "roomId", state, title
           FROM room_topic ORDER BY created_at NULLS LAST, id`,
      ),
      relays: await q(
        `SELECT room::text AS "roomId", id::text AS "relayId", topic_id::text AS "topicId",
                source_seq::int AS "sourceSeq", phase, attempt::int AS "attempt",
                limit_max::int AS "limit", version::int AS "version",
                block_reason AS "blockReason", blocked_from AS "blockedFrom",
                paused_from AS "pausedFrom", proposer_uid, tester_uid, fixer_uid, acceptor_uid,
                input_artifact_id::text AS "inputArtifactId",
                input_artifact_version::int AS "inputArtifactVersion",
                scope->'steps' AS steps, scope->>'deadlineMs' AS "deadlineMs"
           FROM room_relay r WHERE tenant=$1${filter2} ORDER BY created_at, id`,
        args,
      ),
      parties: await q(
        `SELECT room::text AS "roomId", relay::text AS "relayId", role, uid, state, consent
           FROM room_relay_party WHERE tenant=$1${filter} ORDER BY room, relay, role`,
        args,
      ),
      rounds: await q(
        `SELECT room::text AS "roomId", relay::text AS "relayId", round_no::int AS "roundNo",
                kind, attempt_no::int AS "attemptNo", task::text AS "taskId",
                input_artifact_id::text AS "inputArtifactId",
                input_artifact_version::int AS "inputArtifactVersion",
                delivery_state AS "deliveryState",
                delivered_artifact_id::text AS "deliveredArtifactId",
                delivered_artifact_version::int AS "deliveredArtifactVersion",
                outcome, responsible_uid AS "responsibleUid",
                closed_at IS NOT NULL AS "closed"
           FROM room_relay_round WHERE tenant=$1${filter} ORDER BY room, relay, round_no`,
        args,
      ),
      relayEvents: await q(
        `SELECT room::text AS "roomId", relay::text AS "relayId", count(*)::int AS "count"
           FROM room_relay_event WHERE tenant=$1${filter} GROUP BY room, relay`,
        args,
      ),
      relayRequests: await q(
        `SELECT room::text AS "roomId", uid, count(*)::int AS "count"
           FROM room_relay_request WHERE tenant=$1${filter} GROUP BY room, uid`,
        args,
      ),
      tasks: await q(
        `SELECT room::text AS "roomId", id::text AS "taskId", title,
                owner_uid AS "ownerUid", reviewer_uid AS "reviewerUid", state,
                version::int AS "version", attempt_id::text AS "attemptId",
                attempt_no::int AS "attemptNo", depends_on::text[] AS "dependsOn",
                submitted_artifact_id::text AS "submittedArtifactId",
                approved_artifact_id::text AS "approvedArtifactId",
                blocked_reason AS "blockedReason"
           FROM room_task WHERE tenant=$1${filter} ORDER BY created_at, id`,
        args,
      ),
      artifacts: await q(
        `SELECT room::text AS "roomId", id::text AS "artifactId", task::text AS "taskId",
                version::int AS "version", kind, author_uid AS "authorUid"
           FROM room_artifact WHERE tenant=$1${filter} ORDER BY created_at, id`,
        args,
      ),
      leases: await q(
        `SELECT room::text AS "roomId", task::text AS "taskId",
                attempt_id::text AS "attemptId", attempt_no::int AS "attemptNo",
                uid, device_id AS "deviceId", state, end_reason AS "endReason",
                ended_at IS NOT NULL AS "ended"
           FROM room_task_lease WHERE tenant=$1${filter} ORDER BY created_at, attempt_id`,
        args,
      ),
      outbox: await q(
        `SELECT room::text AS "roomId", seq::int AS "seq", category, channel, state,
                attempts::int AS "attempts", needs_check AS "needsCheck",
                retry_at IS NOT NULL AS "retry", text
           FROM room_outbox WHERE tenant=$1${filter} ORDER BY room, seq`,
        args,
      ),
    };
  };
  // D04 (#37): explicit relayTick fixture, only when a line carries
  // {"relayTick": true}. It runs Halo's own relay consumer (sweepRelayTx via
  // relayTick — the same function the real 2s room-tasks worker calls) exactly
  // once against this sandbox's temporary isolated database. It is never
  // invoked by default and never touches any other database.
  const relayTickOnce = async () => {
    const { relayTick } = await load("apps/worker/room-tasks.ts");
    return relayTick(db, Date.now(), process.env);
  };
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
      parent,
      botRemoved: removed,
      denyDirect: deny,
      reports: wantReports,
      focus: focusOpts,
      sync: wantSync,
      expire,
      relay: wantRelay,
      relayTick: wantRelayTick,
    } = JSON.parse(line);
    if (members) ids = members;
    if (lost) lose = true;
    if (removed !== undefined) botRemoved = removed === true;
    if (deny !== undefined) denyDirect = deny === true;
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
              ...(parent ? { parent_id: parent, root_id: parent } : { parent_id: "" }),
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
             (SELECT count(*)::int FROM room_outbox
                WHERE state NOT IN ('delivered','cancelled') OR needs_check) "outboxOpen",
             (SELECT count(*)::int FROM room_outbox WHERE needs_check) "needsCheck",
             (SELECT count(*)::int FROM room_event WHERE kind='answer') answers,
             (SELECT row_to_json(r) FROM (SELECT state,revision,remaining,reopen_required FROM room
                WHERE state!='ended') r) room,
             (SELECT count(*)::int FROM room_job) "jobsTotal",
             (SELECT row_to_json(r) FROM (SELECT id::text,mode,rounds,total_turns,state,terminal,
                next_turn,requester_uid FROM room_request
                ORDER BY created_at DESC,id DESC LIMIT 1) r) request,
             (SELECT coalesce(json_agg(row_to_json(r) ORDER BY owner_uid),'[]'::json)
                FROM (SELECT id::text,owner_uid,state,public_seq FROM room_invitation) r) invitations,
             (SELECT row_to_json(r) FROM (SELECT id::text,title,state FROM room_topic
                WHERE state='active' ORDER BY created_at NULLS LAST,id LIMIT 1) r) topic,
             (SELECT row_to_json(r) FROM (SELECT e.state,e.mode,e.rounds,e.targets,e.proposer_uid,
                (SELECT count(*)::int FROM room_entry_outbox o WHERE o.state='pending') pending,
                (SELECT count(*)::int FROM room_entry_outbox o WHERE o.needs_check) needs_check
                FROM room_entry e ORDER BY e.created_at DESC,e.message_id DESC LIMIT 1) r) entry`);
    const extra: Record<string, any> = {};
    if (wantReports === true) extra.report = await reportProbe(focusOpts ?? {});
    if (focusOpts && typeof focusOpts.roomId === "string")
      extra.focus = await focusProbe(focusOpts.roomId);
    if (wantSync === true) extra.sync = await syncProbe();
    if (expire) extra.expired = await expireFixture(expire);
    if (wantRelay === true)
      extra.relay = await relayProbe(
        typeof focusOpts?.roomId === "string" ? focusOpts.roomId : null,
      );
    if (wantRelayTick === true) extra.relayTicked = await relayTickOnce();
    reply({
      ...snapshot,
      screen: [...screen.values()],
      attempts,
      direct: [...direct],
      directTo: [...directTo],
      directDenied,
      ...extra,
    });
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
