/- Contract checks may be incomplete. A known violation must remain visible
   irrespective of the order of successful or inconclusive checks. -/
namespace Contracts

inductive Result where
  | accepted | violation | unknown
  deriving DecidableEq

private def combine (check : String) (rest : Result) : Result :=
  if "violation" = check ∨ rest = .violation then .violation
  else if check = "match" ∧ rest = .accepted then .accepted
  else .unknown

def aggregate : List String → Result
  | [] => .unknown
  | checks => checks.foldr combine .accepted

private theorem step_ok (check : String) (rest : Result) :
    combine check rest = .accepted ↔ check = "match" ∧ rest = .accepted := by
  unfold combine
  split <;> simp_all
  grind

private theorem step_bad (check : String) (rest : Result) :
    combine check rest = .violation ↔ "violation" = check ∨ rest = .violation := by
  unfold combine
  split <;> simp_all
  split <;> simp

theorem accepted (checks : List String) :
    aggregate checks = .accepted ↔ checks ≠ [] ∧ ∀ c ∈ checks, c = "match" := by
  have fold (xs : List String) :
      xs.foldr combine .accepted = .accepted ↔ ∀ c ∈ xs, c = "match" := by
    induction xs <;> simp_all [step_ok]
  cases checks <;> simp [aggregate, step_ok, fold]

theorem violation (checks : List String) :
    aggregate checks = .violation ↔ "violation" ∈ checks := by
  have fold (xs : List String) :
      xs.foldr combine .accepted = .violation ↔ "violation" ∈ xs := by
    induction xs <;> simp_all [step_bad]
  cases checks <;> simp [aggregate, step_bad, fold]

end Contracts
