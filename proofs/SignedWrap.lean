/- Two's-complement decoding of the low bits. At width w, half is 2^(w-1).
   The proof applies to every positive half and unbounded integer input. -/
def signed (half n : Int) : Int :=
  let bits := n % (2 * half)
  if bits < half then bits else bits - 2 * half

/-- The offset-and-reduce translation in model.binary implements signed decoding. -/
theorem wrap_eq_signed (half n : Int) (positive : 0 < half) :
    (n - -half) % (2 * half) + -half = signed half n := by
  have modulus : 0 < 2 * half := by omega
  have lo := Int.emod_nonneg n (Int.ne_of_gt modulus)
  have hi := Int.emod_lt_of_pos n modulus
  rw [← Int.emod_sub_emod n (2 * half) (-half)]
  simp only [signed]
  split
  · rw [Int.emod_eq_of_lt (by omega) (by omega)]
    omega
  · have shift : n % (2 * half) - -half = n % (2 * half) - half + 2 * half := by omega
    rw [shift, Int.add_emod_right, Int.emod_eq_of_lt (by omega) (by omega)]
    omega

namespace SignedWrap

/-- Both the value and its propagated interval fit the signed type. -/
abbrev Sound (half lo hi value ideal : Int) :=
  (-half ≤ lo ∧ hi < half) ∧ (lo ≤ value ∧ value ≤ hi) ∧ value = signed half ideal

theorem unchanged {half n lo hi : Int} (h : lo ≤ n ∧ n ≤ hi) (fit : -half ≤ lo ∧ hi < half) :
    Sound half lo hi n n := by
  refine ⟨fit, h, ?_⟩
  rw [← wrap_eq_signed half n (by omega), Int.emod_eq_of_lt (by omega) (by omega)]
  omega

theorem wrapped (half n : Int) (pos : 0 < half) :
    Sound half (-half) (half - 1) ((n - -half) % (2 * half) + -half) n := by
  have hm : 0 < 2 * half := by omega
  have lower := Int.emod_nonneg (n - -half) (Int.ne_of_gt hm)
  have upper := Int.emod_lt_of_pos (n - -half) hm
  exact ⟨by omega, by omega, wrap_eq_signed half n pos⟩

end SignedWrap
