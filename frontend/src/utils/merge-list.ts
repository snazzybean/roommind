const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/**
 * A list changed here while it changed elsewhere too: *mine* started from *base*, *theirs* is what
 * is stored by now. An entry untouched here is taken as stored, so a save never brings an old
 * version of it back; one changed, added or removed here stays that way.
 */
export function mergeList<T>(
  base: readonly T[],
  mine: readonly T[],
  theirs: readonly T[],
  keyOf: (entry: T) => string,
): T[] {
  const index = (list: readonly T[]) => new Map(list.map((e) => [keyOf(e), e]));
  const [before, here, stored] = [index(base), index(mine), index(theirs)];
  const kept = mine.flatMap((entry) => {
    const key = keyOf(entry);
    if (!before.has(key) || !same(before.get(key), entry)) return [entry];
    return stored.has(key) ? [stored.get(key)!] : [];
  });
  return [...kept, ...theirs.filter((e) => !here.has(keyOf(e)) && !before.has(keyOf(e)))];
}
