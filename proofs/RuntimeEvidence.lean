/- Each theorem assumes faithful receiver, source, and database observations.
   In particular the driver must really have been killed at the witnessed cut. -/
namespace ObservedDispatch

def resolved (complete unique : Bool) (observations failures : Nat) : Bool :=
  complete && unique && decide (0 < observations) && decide (failures = 0)

/-- A closed site needs a witness at that very site. Adding observations
    elsewhere, including at the same line of a stale file, cannot supply it. -/
theorem witness {Site : Type} [DecidableEq Site] (site : Site)
    (sites : List Site) (complete unique : Bool) (failures : Nat) :
    resolved complete unique (sites.count site) failures = true ↔
      complete = true ∧ unique = true ∧ site ∈ sites ∧ failures = 0 := by
  simp [resolved, List.count_pos_iff, and_assoc]

end ObservedDispatch

namespace Delivery

inductive Result where
  | matched | different | unknown
  deriving DecidableEq

variable {Message : Type} [DecidableEq Message]

def excess (expected received : List Message) : Bool :=
  received.any fun m => decide (expected.count m < received.count m)

def classify (expected received : List Message) (complete : Bool) : Result :=
  if excess expected received then .different
  else if !complete then .unknown
  else if received.Perm expected then .matched else .different

/-- Equality requires positive evidence of completeness and the exact
    multiplicity of every message. Arrival order is immaterial. -/
theorem matched (expected received : List Message) (complete : Bool) :
    classify expected received complete = .matched ↔
      complete = true ∧ ∀ m, received.count m = expected.count m := by
  unfold classify
  by_cases h : excess expected received = true
  · rw [if_pos h]
    simp only [excess, List.any_eq_true, decide_eq_true_eq] at h
    obtain ⟨m, _, gt⟩ := h
    constructor
    · intro e; contradiction
    · rintro ⟨_, eq⟩
      exact False.elim ((Nat.ne_of_lt gt) (eq m).symm)
  · rw [if_neg h]
    cases complete <;> simp [List.perm_iff_count]

/-- Even an incomplete prefix proves a violation once a message is in
    excess. Later deliveries cannot turn it into a match or an unknown. -/
theorem persistent_excess (expected prefixReceived later : List Message)
    (complete : Bool) (h : excess expected prefixReceived = true) :
    classify expected (prefixReceived ++ later) complete = .different := by
  have more : excess expected (prefixReceived ++ later) = true := by
    simp only [excess, List.any_eq_true, decide_eq_true_eq] at h ⊢
    obtain ⟨m, mem, gt⟩ := h
    refine ⟨m, List.mem_append_left _ mem, ?_⟩
    rw [List.count_append]
    omega
  simp [classify, more]

theorem open_window (expected received : List Message) (h : excess expected received = false) :
    classify expected received false = .unknown := by
  simp [classify, h]

end Delivery

namespace Crash

variable {Key : Type} [DecidableEq Key]

def validCut (expected : List Key) (stop : Nat) (reported : List Key)
    (pending : Key) (visible survived : List Key) : Bool :=
  decide (0 < stop ∧ stop < expected.length ∧ expected.Nodup ∧
    reported.length = stop ∧ reported.Nodup ∧ reported ⊆ expected ∧
    pending ∈ expected ∧ pending ∉ reported ∧
    visible.Perm reported ∧ survived.Perm reported)

/-- The open write is absent from both committed snapshots. With successful
    recovery it must be performed once on restart. The independently observed
    surviving rows can replace the driver's claim in the recovery proof. -/
theorem pending_on_restart (expected : List Key) (stop : Nat) (reported : List Key)
    (pending : Key) (visible survived resumed replayed : List Key)
    (cut : validCut expected stop reported pending visible survived)
    (done : Recovery.once expected reported resumed replayed) :
    visible.Perm survived ∧ pending ∉ visible ∧ pending ∉ survived ∧
      resumed.count pending = 1 ∧
      Recovery.once expected survived resumed replayed = true := by
  simp only [validCut, decide_eq_true_eq] at cut
  obtain ⟨_, _, _, _, _, _, wanted, absent, before, after⟩ := cut
  obtain ⟨ne, nd, count, replay⟩ := (Recovery.exactly_once ..).mp done
  refine ⟨before.trans after.symm, fun h => absent (before.mem_iff.mp h),
    fun h => absent (after.mem_iff.mp h), ?_, ?_⟩
  · simpa [List.count_eq_zero.mpr absent, wanted] using count pending
  · apply (Recovery.exactly_once ..).mpr
    exact ⟨ne, nd, fun k => by rw [after.count_eq]; exact count k, replay⟩

end Crash
