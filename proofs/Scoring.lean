/- Every row has a known label and an optional prediction. True means
   a difference, false means a match, and none means insufficient evidence. -/
namespace Scoring

abbrev Row := Bool × Option Bool

structure Counts where
  tp : Nat
  fp : Nat
  fn : Nat
  tn : Nat
  up : Nat
  un : Nat

def tally (rows : List Row) : Counts :=
  ⟨rows.count (true, some true), rows.count (false, some true),
   rows.count (true, some false), rows.count (false, some false),
   rows.count (true, none), rows.count (false, none)⟩

def total (c : Counts) := c.tp + c.fp + c.fn + c.tn + c.up + c.un
def positives (c : Counts) := c.tp + c.fn + c.up
def knownNegatives (c : Counts) := c.fp + c.tn

/-- Exact pairs for precision, recall, false positive rate and unknown rate.
    A zero denominator represents an undefined rate. -/
def report (c : Counts) : List Nat :=
  [c.tp, c.fp, c.fn, c.tn, c.up, c.un, c.tp, c.tp + c.fp,
   c.tp, positives c, c.fp, knownNegatives c, c.up + c.un, total c]

/-- Each label contributes once. An unknown positive stays in the denominator
    of recall. Unknown negatives are outside the decided false positive rate. -/
theorem denominators (rows : List Row) :
    total (tally rows) = rows.length ∧
    positives (tally rows) = rows.countP Prod.fst ∧
    knownNegatives (tally rows) = rows.countP (fun r => !r.1 && r.2.isSome) ∧
    (tally rows).tp + (tally rows).fp = rows.countP (fun r => r.2 == some true) ∧
    (tally rows).up + (tally rows).un = rows.countP (fun r => r.2.isNone) := by
  induction rows with
  | nil => decide
  | cons row rest ih =>
    rcases row with ⟨label, _ | prediction⟩
    · cases label <;>
        simp [total, positives, knownNegatives, tally] at * <;> omega
    · cases label <;> cases prediction <;>
        simp [total, positives, knownNegatives, tally] at * <;> omega

/-- Keep each prediction or replace it by unknown, without changing the labels. -/
inductive Mask : List Row → List Row → Prop
  | nil : Mask [] []
  | keep (row : Row) {xs ys} : Mask xs ys → Mask (row :: xs) (row :: ys)
  | hide (label prediction : Bool) {xs ys} :
      Mask xs ys → Mask ((label, some prediction) :: xs) ((label, none) :: ys)

/-- Masking cannot increase the recall numerator or remove a positive. -/
theorem recall (xs ys : List Row) (h : Mask xs ys) :
    (tally ys).tp ≤ (tally xs).tp ∧ positives (tally ys) = positives (tally xs) := by
  rw [(denominators ys).2.1, (denominators xs).2.1]
  induction h with
  | nil => exact ⟨Nat.le_refl _, rfl⟩
  | keep row _ ih =>
    simp only [tally, List.count_cons, List.countP_cons] at *
    exact ⟨Nat.add_le_add_right ih.1 _, congrArg (· + _) ih.2⟩
  | hide label prediction _ ih =>
    cases label <;> cases prediction <;>
      simp [tally] at * <;> omega

/-- Compare the exact recall fractions by cross multiplication. The same
    denominator is zero on both sides when there are no positive labels. -/
theorem recall_le (xs ys : List Row) (h : Mask xs ys) :
    (tally ys).tp * positives (tally xs) ≤ (tally xs).tp * positives (tally ys) := by
  obtain ⟨num, den⟩ := recall xs ys h
  rw [den]
  exact Nat.mul_le_mul_right _ num

end Scoring
