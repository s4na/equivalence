/- The recorder supplies ordered transaction and publication events, plus
   a separate observation of a durable state change. This contract assumes
   both observations are faithful. It does not identify the changed rows. -/
namespace Publication

inductive Event where
  | begin | write | commit | rollback | publish

inductive State where
  | idle | opened | changed | committed | published | rejected
  deriving DecidableEq

inductive Result where
  | accepted | violation | unknown
  deriving DecidableEq

/-- Keep invalid executions in the model, including any step after publication. -/
def step : State → Event → State
  | .idle, .begin => .opened
  | .opened, .write | .changed, .write => .changed
  | .changed, .commit => .committed
  | .committed, .publish => .published
  | _, _ => .rejected

def verdict : Option (List Event) → Option Bool → Result
  | some events, some durable =>
    if durable ∧ events.foldl step .idle = .published then .accepted else .violation
  | _, _ => .unknown

private def suffix (n : Nat) : List Event :=
  List.replicate n .write ++ [.commit, .publish]

/-- Remaining legal suffixes at each checkpoint. -/
private def remaining : State → List Event → Prop
  | .idle, events => ∃ n, events = .begin :: .write :: suffix n
  | .opened, events => ∃ n, events = .write :: suffix n
  | .changed, events => ∃ n, events = suffix n
  | .committed, events => events = [.publish]
  | .published, events => events = []
  | .rejected, _ => False

private theorem suffix_cases (events : List Event) :
    (∃ n, events = suffix n) ↔
    events = [.commit, .publish] ∨ ∃ n, events = .write :: suffix n := by
  constructor
  · rintro ⟨_ | n, rfl⟩
    · exact Or.inl rfl
    · exact Or.inr ⟨n, by simp [suffix, List.replicate_succ]⟩
  · rintro (rfl | ⟨n, rfl⟩)
    · exact ⟨0, rfl⟩
    · exact ⟨n + 1, by simp [suffix, List.replicate_succ]⟩

private theorem run (state : State) (events : List Event) :
    events.foldl step state = .published ↔ remaining state events := by
  induction events generalizing state with
  | nil => cases state <;> simp [remaining, suffix]
  | cons event rest ih =>
    rw [List.foldl_cons, ih]
    cases state <;> cases event <;> simp [step, remaining, suffix_cases]

/-- Acceptance requires both observations, a nonempty transaction, one
    commit and exactly one subsequent publication. This also suffices. -/
theorem accepted (events : Option (List Event)) (durable : Option Bool) :
    verdict events durable = .accepted ↔
    durable = some true ∧ ∃ n : Nat, events = some
      (.begin :: .write :: (List.replicate n .write ++ [.commit, .publish])) := by
  cases events <;> cases durable <;> simp [verdict, run, remaining, suffix]

theorem unknown (events : Option (List Event)) (durable : Option Bool) :
    verdict events durable = .unknown ↔ events = none ∨ durable = none := by
  cases events <;> cases durable <;> simp [verdict]
  split <;> decide

/-- A common invalid trace still fails the independent contract even when
    both sides give the same complete observations. -/
theorem shared_violation (events : List Event) (durable : Bool)
    (bad : ¬(durable = true ∧ ∃ n : Nat, events =
      .begin :: .write :: (List.replicate n .write ++ [.commit, .publish]))) :
    verdict (some events) (some durable) = .violation := by
  simpa [verdict, run, remaining, suffix] using bad

end Publication
