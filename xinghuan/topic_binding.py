"""Per-topic local Codex session records (B04). Everything stays inside the encrypted Vault."""

import hashlib
import time

from .common import Problem, check, pack, valid_id

AVAILABILITY = ("online", "offline", "rechecking", "revoked")
PRIORITY = ("revoked", "offline", "rechecking")
GATE_MESSAGES = {
    "offline": "本机已离线，已停止新生成，请求已保留",
    "rechecking": "设备重连待核对，已停止新生成，请求已保留",
    "revoked": "授权已撤销，已停止新生成，请求已保留",
}
DEFAULT_GATE = "服务端未启用话题能力，已停止新生成，请求已保留"


def gate_message(availability):
    return GATE_MESSAGES.get(availability, DEFAULT_GATE)


def short_topic(topic_id):
    """Short local display code only; never sent to the server."""
    return topic_id[:8] if isinstance(topic_id, str) else ""


def aggregate_availability(rows):
    """One agent may echo several topic rows; any non-online row wins, most severe first."""
    values = {r.get("availability") for r in rows or []}
    if not values or not values <= set(AVAILABILITY):
        return None
    if values == {"online"}:
        return "online"
    for value in PRIORITY:
        if value in values:
            return value
    return None


def detect_new_threads(baseline, rows, occupied, probe):
    """Pure helper: newly appeared, unoccupied, verified desktop threads. Never auto-bound."""
    known = set(baseline)
    found = []
    for row in rows or []:
        tid = row.get("id")
        if not valid_id(tid) or tid in known or occupied(tid):
            continue
        try:
            title, turns = probe(tid)
        except Problem:
            continue
        if not turns or turns[0].get("status") != "completed" or not valid_id(turns[0].get("id")):
            continue
        found.append({"tid": tid, "title": title if type(title) is str else ""})
    return found


class TopicBook:
    """Vault records keyed by person + device + room + topic + agent.

    Records: ("topic_binding", [site, uid, device, roomId, agentId, topicId]) -> {tid, anchor,
    expiresAtMs, createdAt}; ("topic_agent", [site, uid, device, roomId, agentId]) -> sorted
    topicIds; ("thread_topic", tid) -> key (Vault-wide occupancy); ("topic_claim", pendingKey) ->
    pending reservation; ("job_thread", jobId) -> topicId chosen by the owner for an ambiguous
    job.

    Every mutating method either opens Vault.group_write() itself or is named *_unlocked and
    must run inside the caller's transaction so records, index and occupancy stay consistent.
    Existing ("desktop", "binding"), ("agents", "bindings"), ("job", ...), ("thread", ...) and
    ("room", ...) records are never rewritten.
    """

    def __init__(self, store, now=time.time):
        self.store, self.now = store, now

    # -- low level -------------------------------------------------------------

    @staticmethod
    def _digest(kind, key):
        return hashlib.sha256(pack([kind, key])).digest()

    def _delete(self, kind, key):
        check(self.store.db.in_transaction, "群任务状态需在事务内保存")
        self.store.db.execute("DELETE FROM group_turns WHERE id=?", (self._digest(kind, key),))

    def _expired(self, rec):
        return self.now() * 1000 >= rec.get("expiresAtMs", 0)

    @staticmethod
    def _key(identity, room_id, agent_id, topic_id):
        return [*identity, room_id, agent_id, topic_id]

    @staticmethod
    def _agent_key(identity, room_id, agent_id):
        return [*identity, room_id, agent_id]

    # -- per-topic records -----------------------------------------------------

    def get(self, identity, room_id, agent_id, topic_id, clean=True):
        rec = self.store.group_state("topic_binding", self._key(identity, room_id, agent_id, topic_id))
        if rec is None:
            return None
        if self._expired(rec):
            if clean:
                with self.store.group_write():
                    self.drop_topic_unlocked(identity, room_id, agent_id, topic_id)
            return None
        return dict(rec, topicId=topic_id)

    def records(self, identity, room_id, agent_id, purge=True):
        """Live records for one agent, oldest first; expired ones are cleaned lazily."""
        check(identity and valid_id(room_id) and valid_id(agent_id), "话题会话记录无效")
        ids = self.store.group_state("topic_agent", self._agent_key(identity, room_id, agent_id)) or []
        live, stale = [], []
        for topic_id in ids:
            rec = self.store.group_state(
                "topic_binding", self._key(identity, room_id, agent_id, topic_id)
            )
            if rec is not None and not self._expired(rec):
                live.append(dict(rec, topicId=topic_id))
            else:
                stale.append(topic_id)
        if stale and purge:
            with self.store.group_write():
                for topic_id in stale:
                    self.drop_topic_unlocked(identity, room_id, agent_id, topic_id)
        return live

    def put(self, identity, room_id, agent_id, topic_id, tid, anchor, expires_at):
        with self.store.group_write():
            self.put_unlocked(identity, room_id, agent_id, topic_id, tid, anchor, expires_at)

    def put_unlocked(self, identity, room_id, agent_id, topic_id, tid, anchor, expires_at):
        check(
            identity and valid_id(room_id) and valid_id(agent_id) and valid_id(topic_id),
            "话题会话记录无效",
        )
        check(valid_id(tid) and type(anchor) is str and anchor, "话题会话记录无效")
        key = self._key(identity, room_id, agent_id, topic_id)
        owner = self.store.group_state("thread_topic", tid)
        check(not owner or owner == key, "会话已占用")
        rec = {
            "tid": tid,
            "anchor": anchor,
            "expiresAtMs": int(expires_at),
            "createdAt": int(self.now()),
        }
        self.store.group_state("topic_binding", key, rec)
        agent_key = self._agent_key(identity, room_id, agent_id)
        ids = self.store.group_state("topic_agent", agent_key) or []
        if topic_id not in ids:
            self.store.group_state("topic_agent", agent_key, sorted(ids + [topic_id]))
        self.store.group_state("thread_topic", tid, key)

    def rebind_unlocked(self, identity, room_id, agent_id, topic_id, tid, anchor, expires_at):
        """Point an existing topic at another session and migrate its occupancy."""
        key = self._key(identity, room_id, agent_id, topic_id)
        rec = self.store.group_state("topic_binding", key)
        owner = self.store.group_state("thread_topic", tid)
        check(not owner or owner == key, "会话已占用")
        if rec is not None and rec.get("tid") and rec["tid"] != tid:
            self.release_owner_unlocked(rec["tid"], key)
        created = rec.get("createdAt") if rec else None
        self.put_unlocked(identity, room_id, agent_id, topic_id, tid, anchor, expires_at)
        if created is not None:
            stored = self.store.group_state("topic_binding", key)
            stored["createdAt"] = created
            self.store.group_state("topic_binding", key, stored)

    def set_anchor_unlocked(self, identity, room_id, agent_id, topic_id, anchor):
        key = self._key(identity, room_id, agent_id, topic_id)
        rec = self.store.group_state("topic_binding", key)
        if rec is None or rec.get("anchor") == anchor or type(anchor) is not str or not anchor:
            return
        rec["anchor"] = anchor
        self.store.group_state("topic_binding", key, rec)

    def reserve_owner_unlocked(self, tid, key):
        owner = self.store.group_state("thread_topic", tid)
        check(not owner or owner == key, "会话已占用")
        self.store.group_state("thread_topic", tid, key)

    def release_owner_unlocked(self, tid, key):
        if self.store.group_state("thread_topic", tid) == key:
            self._delete("thread_topic", tid)

    def drop_topic(self, identity, room_id, agent_id, topic_id):
        with self.store.group_write():
            self.drop_topic_unlocked(identity, room_id, agent_id, topic_id)

    def drop_topic_unlocked(self, identity, room_id, agent_id, topic_id):
        key = self._key(identity, room_id, agent_id, topic_id)
        rec = self.store.group_state("topic_binding", key)
        if rec is not None:
            self._delete("topic_binding", key)
            if rec.get("tid"):
                self.release_owner_unlocked(rec["tid"], key)
        agent_key = self._agent_key(identity, room_id, agent_id)
        ids = self.store.group_state("topic_agent", agent_key) or []
        if topic_id in ids:
            ids = [t for t in ids if t != topic_id]
            if ids:
                self.store.group_state("topic_agent", agent_key, ids)
            else:
                self._delete("topic_agent", agent_key)

    def drop_agent_unlocked(self, identity, room_id, agent_id):
        agent_key = self._agent_key(identity, room_id, agent_id)
        for topic_id in list(self.store.group_state("topic_agent", agent_key) or []):
            self.drop_topic_unlocked(identity, room_id, agent_id, topic_id)

    # -- pending reservations --------------------------------------------------

    def claim_unlocked(self, claim_key, identity, room_id, topic_id, tid, anchor, expires_at):
        check(claim_key and identity and valid_id(room_id), "话题会话记录无效")
        self.store.group_state(
            "topic_claim",
            claim_key,
            {
                "identity": list(identity),
                "roomId": room_id,
                "topicId": topic_id,
                "tid": tid,
                "anchor": anchor,
                "expiresAtMs": int(expires_at),
            },
        )

    def drop_claim_unlocked(self, claim_key):
        if claim_key:
            self._delete("topic_claim", claim_key)

    # -- job topic selection ---------------------------------------------------

    def choose(self, job_id, topic_id):
        with self.store.group_write():
            self.choose_unlocked(job_id, topic_id)

    def choose_unlocked(self, job_id, topic_id):
        check(job_id and valid_id(topic_id), "话题编号无效")
        self.store.group_state("job_thread", job_id, topic_id)

    def choice(self, job_id):
        if not job_id:
            return None
        return self.store.group_state("job_thread", job_id)

    def clear_choice_unlocked(self, job_id):
        if job_id:
            self._delete("job_thread", job_id)

    # -- matching --------------------------------------------------------------

    def resolve(self, identity, room_id, agent_id, topic_ids, client, job_id=None):
        """Pick one local session for a round from Vault records only.

        Never reads recency or thread list order. Unique match -> reuse; several -> ambiguous
        unless the owner already chose one for this job; none -> guide the owner.
        """
        result = {
            "status": "none",
            "topicId": None,
            "tid": None,
            "title": "",
            "anchor": None,
            "candidates": [],
            "skipped": [],
        }
        if not identity or not agent_id or not topic_ids:
            result["skipped"] = [{"topicId": None, "reason": "没有服务端回显的话题关联"}]
            return result
        allowed = set(topic_ids)
        candidates = []
        for rec in self.records(identity, room_id, agent_id):
            topic_id = rec["topicId"]
            if topic_id not in allowed:
                result["skipped"].append({"topicId": topic_id, "reason": "服务端当前未关联此话题"})
                continue
            key = self._key(identity, room_id, agent_id, topic_id)
            if self.store.group_state("thread_topic", rec["tid"]) != key:
                result["skipped"].append({"topicId": topic_id, "reason": "会话占用已变化"})
                continue
            try:
                title, turns = client.snapshot(rec["tid"])
            except Problem:
                result["skipped"].append({"topicId": topic_id, "reason": "会话不可用"})
                continue
            if not turns or turns[0].get("status") != "completed" or not valid_id(turns[0].get("id")):
                result["skipped"].append({"topicId": topic_id, "reason": "会话没有已完成的本轮"})
                continue
            candidates.append(
                {
                    "topicId": topic_id,
                    "short": short_topic(topic_id),
                    "tid": rec["tid"],
                    "title": title if type(title) is str else "",
                    "anchor": rec["anchor"],
                }
            )
        result["candidates"] = candidates
        if not candidates:
            return result
        if len(candidates) == 1:
            picked, status = candidates[0], "unique"
        else:
            chosen = self.choice(job_id) if job_id else None
            picked = next((c for c in candidates if c["topicId"] == chosen), None)
            if picked is None:
                result["status"] = "ambiguous"
                return result
            status = "chosen"
        result.update(
            status=status,
            topicId=picked["topicId"],
            tid=picked["tid"],
            title=picked["title"],
            anchor=picked["anchor"],
        )
        return result
