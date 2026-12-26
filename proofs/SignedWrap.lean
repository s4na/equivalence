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
