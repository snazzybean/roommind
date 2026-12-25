import { expect, test } from "vitest";
import { mergeList } from "./merge-list";

type Entry = { id: string; v?: number };
const merge = (base: Entry[], mine: Entry[], theirs: Entry[]) =>
  mergeList(base, mine, theirs, (e) => e.id);

test("an entry untouched here is taken as stored, a changed one stays", () => {
  expect(
    merge(
      [
        { id: "a", v: 1 },
        { id: "b", v: 1 },
      ],
      [
        { id: "a", v: 1 },
        { id: "b", v: 2 },
      ],
      [
        { id: "a", v: 3 },
        { id: "b", v: 1 },
      ],
    ),
  ).toEqual([
    { id: "a", v: 3 },
    { id: "b", v: 2 },
  ]);
});

test("added and removed on both sides", () => {
  const [a, b, c, d] = ["a", "b", "c", "d"].map((id) => ({ id }));
  // a removed here, b removed elsewhere, c added here, d added elsewhere
  expect(merge([a, b], [b, c], [a, d])).toEqual([c, d]);
  expect(merge([a], [a], [])).toEqual([]);
  expect(merge([], [], [a])).toEqual([a]);
});
