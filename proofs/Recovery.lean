/- The expected keys and the committed effects at each stage come from the driver.
   This criterion assumes the observations are complete and faithful. -/
namespace Recovery

variable {Key : Type} [DecidableEq Key]

def once (expected interrupted resumed replayed : List Key) : Bool :=
  decide (expected ≠ [] ∧ expected.Nodup ∧
    (interrupted ++ resumed).Perm expected ∧ replayed = [])

/-- Every expected key accounts for exactly one effect across the interruption.
    Other keys have no effects, and replay contributes none. -/
theorem exactly_once (expected interrupted resumed replayed : List Key) :
    once expected interrupted resumed replayed = true ↔
      expected ≠ [] ∧ expected.Nodup ∧
      (∀ k, interrupted.count k + resumed.count k = if k ∈ expected then 1 else 0) ∧
      replayed = [] := by
  simp only [once, decide_eq_true_eq, List.perm_iff_count, List.count_append]
  constructor
  · rintro ⟨nonempty, unique, counts, replay⟩
    exact ⟨nonempty, unique, fun k => (counts k).trans unique.count, replay⟩
  · rintro ⟨nonempty, unique, counts, replay⟩
    exact ⟨nonempty, unique, fun k => (counts k).trans unique.count.symm, replay⟩

end Recovery
