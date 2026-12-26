/- The four corners used by model.binary enclose the entire integer rectangle.
   This also covers intervals that straddle zero. -/
namespace Bounds

abbrev Within (lo hi x : Int) := lo ≤ x ∧ x ≤ hi

abbrev Corners (f : Int → Int → Int) (a b c d lo hi : Int) :=
  Within lo hi (f a c) ∧ Within lo hi (f a d) ∧
  Within lo hi (f b c) ∧ Within lo hi (f b d)

variable {a b c d x y lo hi : Int}

theorem add (hx : Within a b x) (hy : Within c d y)
    (ends : Corners (· + ·) a b c d lo hi) : Within lo hi (x + y) := by
  simp only [Corners, Within] at *
  omega

theorem sub (hx : Within a b x) (hy : Within c d y)
    (ends : Corners (· - ·) a b c d lo hi) : Within lo hi (x - y) := by
  simp only [Corners, Within] at *
  omega

private theorem scale {k : Int} (hx : Within a b x)
    (ha : Within lo hi (a * k)) (hb : Within lo hi (b * k)) :
    Within lo hi (x * k) := by
  rcases Int.le_total 0 k with h | h
  · exact ⟨Int.le_trans ha.1 (Int.mul_le_mul_of_nonneg_right hx.1 h),
           Int.le_trans (Int.mul_le_mul_of_nonneg_right hx.2 h) hb.2⟩
  · exact ⟨Int.le_trans hb.1 (Int.mul_le_mul_of_nonpos_right hx.2 h),
           Int.le_trans (Int.mul_le_mul_of_nonpos_right hx.1 h) ha.2⟩

theorem mul (hx : Within a b x) (hy : Within c d y)
    (ends : Corners (· * ·) a b c d lo hi) : Within lo hi (x * y) := by
  rcases ends with ⟨ac, ad, bc, bd⟩
  rw [Int.mul_comm]
  apply scale hy
  · rw [Int.mul_comm]
    exact scale hx ac bc
  · rw [Int.mul_comm]
    exact scale hx ad bd

end Bounds
