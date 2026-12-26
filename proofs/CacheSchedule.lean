/- Project a linearized trace onto one update, one reader and one or
   more post-commit deletions. A read includes fetching on a miss.
   A cache hit causes no fill. No other writers or evictions intervene. -/
namespace CacheSchedule

inductive Slot where
  | empty | old | current
  deriving DecidableEq

inductive Verdict where
  | accepted | violation | unknown
  deriving DecidableEq

/-- The first deletion decides if a warm slot is still present on read.
    The last deletion decides if the fill can survive. -/
def finalSlot (warm : Bool) (read fill commit first last : Nat) : Slot :=
  if last < fill then
    if warm = true ∧ read < first then .empty
    else if read < commit then .old else .current
  else .empty

/-- No number of retries eliminates a late stale refill if the initial
    cache is empty and the reader spans the entire update. -/
theorem stale_iff (warm : Bool) (read fill commit first last : Nat)
    (ordered : commit < first) :
    finalSlot warm read fill commit first last = .old ↔
    warm = false ∧ read < commit ∧ last < fill := by
  by_cases survives : last < fill
  · by_cases old : read < commit
    · have early := Nat.lt_trans old ordered
      cases warm <;> simp [finalSlot, survives, old, early]
    · simp [finalSlot, survives, old]
      split <;> decide
  · simp [finalSlot, survives]

def assess (model : Slot) : Option Slot → Verdict
  | none => .unknown
  | some observed =>
    if observed ≠ model then .unknown
    else if observed = .old then .violation else .accepted

/-- A missing or contradictory observation cannot confirm a schedule. -/
theorem unknown_iff (model : Slot) (observed : Option Slot) :
    assess model observed = .unknown ↔ observed ≠ some model := by
  cases model <;> cases observed with
  | none => decide
  | some value => cases value <;> decide

theorem violation_iff (warm : Bool) (read fill commit first last : Nat)
    (ordered : commit < first) (observed : Option Slot) :
    assess (finalSlot warm read fill commit first last) observed = .violation ↔
    observed = some .old ∧ warm = false ∧ read < commit ∧ last < fill := by
  rw [← stale_iff warm read fill commit first last ordered]
  cases finalSlot warm read fill commit first last <;> cases observed with
  | none => decide
  | some value => cases value <;> decide

end CacheSchedule
