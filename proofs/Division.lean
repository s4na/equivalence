/- Z3 uses Euclidean division. Compare the two encodings to Lean's
   floor division (Ruby) and truncation toward zero (Go). -/

theorem ruby_pos (x d : Int) (hd : 0 < d) :
    x / d = x.fdiv d :=
  (Int.fdiv_eq_ediv_of_nonneg x (by omega)).symm

theorem ruby_neg (x d : Int) (hd : 0 < d) :
    (-x) / d = x.fdiv (-d) := by
  rw [ruby_pos (-x) d hd, ← Int.neg_fdiv_neg x (-d), Int.neg_neg]

def magnitude (x d : Int) : Int := (if x > 0 then x else -x) / d

theorem go_pos (x d : Int) :
    (if x < 0 ↔ False then magnitude x d else -magnitude x d) = x.tdiv d := by
  by_cases h : x < 0
  · have hn : ¬ x > 0 := by omega
    simp [h, magnitude, hn]
    rw [← Int.tdiv_eq_ediv_of_nonneg (by omega), Int.neg_tdiv, Int.neg_neg]
  · have eq : (if x > 0 then x else -x) = x := by split <;> omega
    simp [h, magnitude, eq, Int.tdiv_eq_ediv_of_nonneg (a := x) (by omega)]

theorem go_neg (x d : Int) :
    (if x < 0 ↔ True then magnitude x d else -magnitude x d) = x.tdiv (-d) := by
  rw [Int.tdiv_neg, ← go_pos]
  by_cases h : x < 0 <;> simp [h]

theorem ruby_rem {x d q : Int} (h : q = x.fdiv d) :
    x - q * d = x.fmod d := by rw [h, Int.fmod_def, Int.mul_comm]

theorem go_rem {x d q : Int} (h : q = x.tdiv d) :
    x - q * d = x.tmod d := by rw [h, Int.tmod_def, Int.mul_comm]
