// Crenspire Glass UI (MIT). From the official liquid-glass registry.
/* Chooses which glass shapes the shader draws this frame. The shader has a fixed number of
   slots and two layers, so: layer 0 first, larger shapes first, a child only if its parent is
   drawn, and nothing deeper than one level of nesting. Undrawn shapes keep their CSS glass. */

                                                                                   

export function selectShapes(cands                  , max        )                     {
  const byId = new Map(cands.map(c => [c.id, c]))
  const depth = (c                ) => {
    let d = 0
    for (let p = c.parent; p !== null && byId.has(p); p = byId.get(p) .parent) d++
    return d
  }
  const ordered = cands
    .map(c => ({ c, d: depth(c) }))
    .filter(x => x.d <= 1)
    .sort((a, b) => a.d - b.d || b.c.area - a.c.area)
  const out = new Map               ()
  for (const { c, d } of ordered) {
    if (out.size >= max) break
    if (d === 1 && !out.has(c.parent )) continue
    out.set(c.id, d         )
  }
  return out
}
