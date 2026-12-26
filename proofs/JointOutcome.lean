/- Model the exclusion loop after observations and serial controls have been
   validated. A layer identifies any checked result, status or stored value.
   This model assumes the driver measured the selected observations correctly. -/
namespace JointOutcome

variable {Order Layer : Type} (layers : List Layer) (agrees : Order → Layer → Bool)

def exclusions : List Order → Option (List (Order × List Layer))
  | [] => some []
  | order :: rest =>
    let paths := layers.filter (fun layer => !agrees order layer)
    if paths.isEmpty then none
    else (exclusions rest).map ((order, paths) :: ·)

/-- A trial escapes exclusion exactly when one order explains every layer. -/
theorem consistent (orders : List Order) :
    exclusions layers agrees orders = none ↔
    ∃ order ∈ orders, ∀ layer ∈ layers, agrees order layer = true := by
  induction orders with
  | nil => simp [exclusions]
  | cons order rest ih =>
    simp only [exclusions, List.isEmpty_iff, List.filter_eq_nil_iff, Bool.not_eq_true',
               Bool.not_eq_false, List.mem_cons, or_and_right, exists_or, exists_eq_left]
    split <;> rename_i h
    · exact iff_of_true rfl (Or.inl h)
    · rw [Option.map_eq_none_iff, ih, or_iff_right h]

/-- A conflict requires a concrete difference for every serial order. -/
theorem conflict (orders : List Order) :
    (exclusions layers agrees orders).isSome = true ↔
    ∀ order ∈ orders, ∃ layer ∈ layers, agrees order layer = false := by
  simp [← Option.ne_none_iff_isSome, consistent]

end JointOutcome
