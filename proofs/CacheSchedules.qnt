module CacheSchedules {
  // -1 denotes a miss; 0 and 1 denote the versions before and after commit.
  type State = { db: int, slot: int, pending: int }
  pure def start(warm: bool): State =
    { db: 0, slot: if (warm) 0 else -1, pending: -1 }

  pure def step(s: State, event: str): State =
    if (event == "read") { ...s, pending: if (s.slot == -1) s.db else -1 }
    else if (event == "fill") (if (s.pending == -1) s else { ...s, slot: s.pending })
    else if (event == "commit") { ...s, db: 1 }
    else { ...s, slot: -1 }

  // Insert read and fill into all ordered pairs of writer gaps.
  pure def orders(retry: bool): Set[List[str]] = {
    val w = if (retry) ["commit", "invalidate", "retry"] else ["commit", "invalidate"]
    val n = w.length()
    0.to(n).map(i => i.to(n).map(j =>
      w.slice(0, i).append("read").concat(w.slice(i, j)).append("fill").concat(w.slice(j, n))
    )).flatten()
  }

  pure def stale(warm: bool, retry: bool): Set[List[str]] =
    orders(retry).filter(trace => trace.foldl(start(warm), (s, op) => step(s, op)).slot == 0)

  run coldTest = all {
    assert(orders(false).size() == 6),
    assert(stale(false, false) == Set(["read", "commit", "invalidate", "fill"])),
    assert(orders(true).size() == 10),
    assert(stale(false, true) == Set(["read", "commit", "invalidate", "retry", "fill"]))
  }

  run warmTest = all {
    assert(stale(true, false).size() == 0),
    assert(stale(true, true).size() == 0)
  }
}
