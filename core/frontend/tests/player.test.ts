import test from "node:test";
import assert from "node:assert/strict";
import { editQueue, ListeningTime, shuffled } from "../lib/player";
import { card, wavePath } from "../lib/api";
const items = ["1", "2", "3", "4"].map((id) => ({
  title: "Song " + id,
  id: "tr_" + id,
}));
test("Queue preserves the playing entry on moves and deletions", () => {
  const q = { items, index: 2 };
  const m = editQueue(q, 0, 3);
  assert.equal(m.items[m.index], items[2]);
  assert.equal(editQueue(m, 1, 3).index, 3);
  assert.equal(editQueue(m, 0, null).index, 0);
  assert.equal(editQueue(q, 2, null), q);
  assert.deepEqual(shuffled(q).items.slice(0, 3), items.slice(0, 3));
});
test("Wave excludes the last 200 songs and preserves its station", () => {
  const url = new URL(
    wavePath({ genre: "Hip-Hop & R&B" }, Array(60).fill(items).flat()),
    "https://example.test",
  );
  assert.equal(url.searchParams.get("genre"), "Hip-Hop & R&B");
  assert.equal(url.searchParams.get("exclude")?.split(",").length, 200);
  assert.equal(card({ ...items[0], artist_id: "ar_4" }).artist_id, "4");
  assert.equal(card(items[0]).id, "1");
});
test("Seeking and pausing do not earn listening time, qualification is sent once", () => {
  const m = new ListeningTime();
  m.start(0, 0);
  m.tick(200, 1000);
  assert.equal(m.packet(true), undefined);
  m.start(200, 10000);
  m.tick(229, 39000);
  assert.deepEqual(m.packet(), {
    seconds: 30,
    qualified: true,
    completed: false,
  });
  m.tick(260, 70000);
  assert.deepEqual(m.packet(), {
    seconds: 31,
    qualified: false,
    completed: false,
  });
});
