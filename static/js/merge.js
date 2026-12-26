// Reconciliation for data that can arrive late or partial. No DOM in here.

// Events are merge-only: a reply can add to what is on screen, never remove
// from it. The ledger removes nothing; a removal is a tombstone event, which
// marks its target. Returns a new list in ledger order.
export function mergeEvents(known, incoming) {
  const byId = new Map(known.map((e) => [e.event_id, e]));
  for (const event of incoming) {
    const old = byId.get(event.event_id);
    byId.set(event.event_id, { ...event, removed_by: event.removed_by || (old && old.removed_by) || null });
  }
  for (const event of byId.values()) {
    const target = event.supersedes && byId.get(event.supersedes);
    if (target) byId.set(event.supersedes, { ...target, removed_by: event.type });
  }
  return [...byId.values()].sort((a, b) => a.seq - b.seq);
}

// A snapshot taken before the one on screen (lower ledger head) is ignored.
export function newest(shown, incoming) {
  return shown && incoming.head < shown.head ? shown : incoming;
}
