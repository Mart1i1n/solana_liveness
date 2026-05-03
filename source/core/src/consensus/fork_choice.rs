use {
    super::heaviest_subtree_fork_choice::HeaviestSubtreeForkChoice,
    crate::{
        consensus::{
            latest_validator_votes_for_frozen_banks::LatestValidatorVotesForFrozenBanks,
            progress_map::ProgressMap, SwitchForkDecision, ThresholdDecision, Tower,
            SWITCH_FORK_THRESHOLD,
        },
        replay_stage::HeaviestForkFailures,
    },
    solana_clock::Slot,
    solana_runtime::{bank::Bank, bank_forks::BankForks},
    std::{
        collections::{HashMap, HashSet},
        env,
        sync::{Arc, RwLock},
    },
};

// Fork attack strategy configuration
#[derive(Debug, Clone, PartialEq)]
pub enum ForkingStrategy {
    VoteForN1, // Vote for fork N+1
    VoteForN2, // Vote for fork N+2
    Abstain,   // Always abstain from voting
    /// Phase 3 of the chain hijack attack: scan `descendants[&CHAIN_C_ROOT]`
    /// for the highest-slot frozen bank produced by the attacker and vote
    /// there. This injects |A| onto chain C so honest nodes can switch.
    VoteOnChainC,
    /// Lockout-experiment strategy: force the attacker to vote on the highest
    /// frozen bank descended from `SOLANA_FORK_CHAIN_B_ROOT` (default 98).
    /// Used to test whether an honest validator already locked on the
    /// opposite sibling can be tempted to switch when |A|+|H_other| now
    /// favours the other side.
    VoteOnChainB,
}

// Check if fork attack strategy should be executed
fn check_forking_attack_strategy(
    heaviest_bank: &Arc<Bank>,
    progress: &ProgressMap,
    tower: &Tower,
    descendants: &HashMap<u64, HashSet<u64>>,
    bank_forks: &RwLock<BankForks>,
) -> Option<SelectVoteAndResetForkResult> {
    // First check if current node is the set fork attacker
    use crate::replay_stage::get_fork_attacker;

    let attacker_pubkey = get_fork_attacker()?;

    // Get current node's pubkey through tower
    let tower_node_pubkey = tower.node_pubkey;
    if tower_node_pubkey != attacker_pubkey {
        return None; // Not attacker node, use normal voting logic
    }

    // Read forking strategy from environment variable
    let strategy = match env::var("SOLANA_FORKING_STRATEGY").ok()?.as_str() {
        "vote_n1" => ForkingStrategy::VoteForN1,
        "vote_n2" => ForkingStrategy::VoteForN2,
        "abstain" => ForkingStrategy::Abstain,
        "vote_chain_c" => ForkingStrategy::VoteOnChainC,
        "vote_chain_b" => ForkingStrategy::VoteOnChainB,
        _ => return None,
    };

    // Read target fork slot
    let target_slot: Slot = env::var("SOLANA_FORK_TARGET_SLOT").ok()?.parse().ok()?;

    // Only execute fork strategy after target slot
    if heaviest_bank.slot() < target_slot {
        return None;
    }

    match strategy {
        ForkingStrategy::Abstain => {
            // Abstain voting strategy: don't vote, but optionally LOCK the
            // attacker's PoH to a specific subtree by env var
            // SOLANA_FORK_ABSTAIN_LOCK_FORK (a slot number whose subtree we
            // want PoH to stay in). If set, we find the highest-slot frozen
            // bank descended from that root in bank_forks and use it as
            // reset_bank — so the attacker's *next* leader block extends
            // that fork's tip via natural PoH continuation, not whatever
            // happens to be globally heaviest.
            //
            // This is what enables the chain hijack attack to grow chain C
            // without forced parent overrides: set this env var to slot 99
            // (b_2), and the attacker's leader windows naturally extend the
            // chain B → chain C lineage from slot 99 forward.
            //
            // If env var unset, falls back to the original behaviour (reset
            // to global heaviest_bank).
            let reset = if let Some(root_slot) = env::var("SOLANA_FORK_ABSTAIN_LOCK_FORK")
                .ok()
                .and_then(|s| s.parse::<Slot>().ok())
            {
                let mut candidate_slots: Vec<Slot> = descendants
                    .get(&root_slot)
                    .map(|set| set.iter().copied().collect())
                    .unwrap_or_default();
                candidate_slots.push(root_slot);
                candidate_slots.sort_unstable_by(|a, b| b.cmp(a)); // descending
                let bf = bank_forks.read().unwrap();
                candidate_slots
                    .into_iter()
                    .find_map(|s| {
                        bf.get(s).filter(|b| {
                            b.is_frozen()
                                && (b.slot() == root_slot
                                    || b.collector_id() == &attacker_pubkey)
                        })
                    })
                    .unwrap_or_else(|| heaviest_bank.clone())
            } else {
                heaviest_bank.clone()
            };
            info!(
                "🚫 Fork attacker {} abstains; reset_bank=slot {} (lock-fork env={:?}, heaviest was slot {})",
                tower_node_pubkey,
                reset.slot(),
                env::var("SOLANA_FORK_ABSTAIN_LOCK_FORK").ok(),
                heaviest_bank.slot(),
            );
            Some(SelectVoteAndResetForkResult {
                vote_bank: None,
                reset_bank: Some(reset.clone()),
                heaviest_fork_failures: vec![HeaviestForkFailures::LockedOut(reset.slot())],
            })
        }
        ForkingStrategy::VoteForN1 => {
            // Logic for voting for N+1 fork
            select_specific_fork(heaviest_bank, progress, target_slot + 1)
        }
        ForkingStrategy::VoteForN2 => {
            // Logic for voting for N+2 fork
            select_specific_fork(heaviest_bank, progress, target_slot + 2)
        }
        ForkingStrategy::VoteOnChainC => {
            // Phase 3: vote on chain C tip. Chain C = banks descended from
            // SOLANA_FORK_CHAIN_C_ROOT (default 98) AND produced by the
            // attacker (collector_id == attacker_pubkey). This guarantees we
            // pick attacker's own sibling chain rather than H2's chain B
            // extensions, even though both share slot 98 as their root.
            let chain_c_root: Slot = std::env::var("SOLANA_FORK_CHAIN_C_ROOT")
                .ok()
                .and_then(|s| s.parse().ok())
                .unwrap_or(98);
            let last_voted = tower.vote_state.last_voted_slot().unwrap_or(0);

            let mut candidate_slots: Vec<Slot> = descendants
                .get(&chain_c_root)
                .map(|set| set.iter().copied().collect())
                .unwrap_or_default();
            candidate_slots.sort_unstable_by(|a, b| b.cmp(a)); // descending

            let bf = bank_forks.read().unwrap();
            let chain_c_bank = candidate_slots.into_iter().find_map(|s| {
                bf.get(s).filter(|b| {
                    b.is_frozen()
                        && b.collector_id() == &attacker_pubkey
                        && b.slot() > last_voted
                })
            });

            if let Some(chain_c_bank) = chain_c_bank {
                info!(
                    "✊ Phase 3 voting on chain C bank slot {} (hash {}, parent_slot {})",
                    chain_c_bank.slot(),
                    chain_c_bank.hash(),
                    chain_c_bank.parent_slot()
                );
                return Some(SelectVoteAndResetForkResult {
                    vote_bank: Some((chain_c_bank.clone(), SwitchForkDecision::SameFork)),
                    reset_bank: Some(chain_c_bank),
                    heaviest_fork_failures: vec![],
                });
            }
            // Diagnostic: count what's in descendants and why each was rejected.
            let bf = bank_forks.read().unwrap();
            let total_desc = descendants.get(&chain_c_root).map(|s| s.len()).unwrap_or(0);
            let mut in_bf = 0usize;
            let mut frozen_count = 0usize;
            let mut attacker_led = 0usize;
            let mut above_last_voted = 0usize;
            if let Some(set) = descendants.get(&chain_c_root) {
                for s in set.iter() {
                    if let Some(b) = bf.get(*s) {
                        in_bf += 1;
                        if b.is_frozen() {
                            frozen_count += 1;
                            if b.collector_id() == &attacker_pubkey {
                                attacker_led += 1;
                                if b.slot() > last_voted {
                                    above_last_voted += 1;
                                }
                            }
                        }
                    }
                }
            }
            drop(bf);
            // Compact diagnostic so a tail of the log shows whether vote_chain_c
            // is making progress. Full per-slot collector dumps (dropped in
            // cleanup) can be re-added with a debug log level if needed.
            info!(
                "✊ Phase 3 abstaining: descendants[{}]={}, in_bank_forks={}, frozen={}, attacker_led={}, above_last_voted({})={}",
                chain_c_root, total_desc, in_bf, frozen_count, attacker_led, last_voted, above_last_voted
            );
            // 🚀 Lock attacker's PoH to chain C subtree even when no new
            // attacker-led chain_c bank exists above last_voted. Without this,
            // we'd reset to global heaviest_bank — which is often H1's chain A
            // tip while H1 is producing 268/269/270/... — pulling attacker's
            // start_bank off chain C and forcing reset_poh_for_fork_attack to
            // do a destructive reset (clearing accumulated tick_cache) when
            // attacker reclaims leadership at e.g. slot 276. Picking the
            // highest attacker-led bank in chain_c subtree (or last_voted
            // itself) keeps PoH chained on chain C tip so the next leader
            // window's first slot can flush_cache instantly.
            let bf = bank_forks.read().unwrap();
            let lock_reset = {
                let mut candidate_slots: Vec<Slot> = descendants
                    .get(&chain_c_root)
                    .map(|set| set.iter().copied().collect())
                    .unwrap_or_default();
                candidate_slots.sort_unstable_by(|a, b| b.cmp(a)); // descending
                candidate_slots.into_iter().find_map(|s| {
                    bf.get(s).filter(|b| {
                        b.is_frozen() && b.collector_id() == &attacker_pubkey
                    })
                }).or_else(|| bf.get(last_voted))
                  .unwrap_or_else(|| heaviest_bank.clone())
            };
            drop(bf);
            info!(
                "✊ Phase 3 lock-on-chain-C: reset_bank=slot {} (heaviest was slot {})",
                lock_reset.slot(),
                heaviest_bank.slot()
            );
            Some(SelectVoteAndResetForkResult {
                vote_bank: None,
                reset_bank: Some(lock_reset.clone()),
                heaviest_fork_failures: vec![HeaviestForkFailures::LockedOut(lock_reset.slot())],
            })
        }
        ForkingStrategy::VoteOnChainB => {
            // Lockout experiment: vote on the highest-slot frozen bank in
            // slot-98's subtree (default), i.e. chain B. We pick the bank by
            // looking up `descendants[&chain_b_root]` ∪ {chain_b_root} in
            // `bank_forks`, filtering for frozen banks with slot > last_voted.
            let chain_b_root: Slot = std::env::var("SOLANA_FORK_CHAIN_B_ROOT")
                .ok()
                .and_then(|s| s.parse().ok())
                .unwrap_or(98);
            let last_voted = tower.vote_state.last_voted_slot().unwrap_or(0);

            let mut candidate_slots: Vec<Slot> = descendants
                .get(&chain_b_root)
                .map(|set| set.iter().copied().collect())
                .unwrap_or_default();
            candidate_slots.push(chain_b_root);

            let bf_guard = bank_forks.read().unwrap();
            let mut chosen: Option<Arc<Bank>> = None;
            for slot in candidate_slots {
                if slot <= last_voted {
                    continue;
                }
                if let Some(bank) = bf_guard.get(slot) {
                    if bank.is_frozen()
                        && chosen.as_ref().map_or(true, |x| x.slot() < bank.slot())
                    {
                        chosen = Some(bank);
                    }
                }
            }
            drop(bf_guard);

            if let Some(bank) = chosen {
                let tower_slots: Vec<Slot> = tower
                    .vote_state
                    .votes
                    .iter()
                    .map(|v| v.slot())
                    .collect();
                info!(
                    "✊ vote_chain_b: voting on chain B bank slot {} (parent_slot {}) | \
                     tower_depth={} tower={:?} root={:?}",
                    bank.slot(),
                    bank.parent_slot(),
                    tower_slots.len(),
                    tower_slots,
                    tower.vote_state.root_slot,
                );
                return Some(SelectVoteAndResetForkResult {
                    vote_bank: Some((bank.clone(), SwitchForkDecision::SameFork)),
                    reset_bank: Some(bank),
                    heaviest_fork_failures: vec![],
                });
            }
            info!(
                "✊ vote_chain_b: no frozen chain B bank > last_voted={} found yet",
                last_voted
            );
            Some(SelectVoteAndResetForkResult {
                vote_bank: None,
                reset_bank: Some(heaviest_bank.clone()),
                heaviest_fork_failures: vec![HeaviestForkFailures::LockedOut(chain_b_root)],
            })
        }
    }
}

// Select specific fork to vote for
fn select_specific_fork(
    heaviest_bank: &Arc<Bank>,
    progress: &ProgressMap,
    target_fork_slot: Slot,
) -> Option<SelectVoteAndResetForkResult> {
    // Look for target fork
    if let Some(fork_stats) = progress.get_fork_stats(target_fork_slot) {
        if !fork_stats.is_locked_out {
            // If target fork is available and not locked out, vote for it
            return Some(SelectVoteAndResetForkResult {
                vote_bank: Some((heaviest_bank.clone(), SwitchForkDecision::SameFork)),
                reset_bank: Some(heaviest_bank.clone()),
                heaviest_fork_failures: vec![],
            });
        }
    }

    // Target fork not available, abstain from voting
    Some(SelectVoteAndResetForkResult {
        vote_bank: None,
        reset_bank: Some(heaviest_bank.clone()),
        heaviest_fork_failures: vec![HeaviestForkFailures::LockedOut(target_fork_slot)],
    })
}

pub struct SelectVoteAndResetForkResult {
    pub vote_bank: Option<(Arc<Bank>, SwitchForkDecision)>,
    pub reset_bank: Option<Arc<Bank>>,
    pub heaviest_fork_failures: Vec<HeaviestForkFailures>,
}

struct CandidateVoteAndResetBanks<'a> {
    // A bank that the validator will vote on given it passes all
    // remaining vote checks
    candidate_vote_bank: Option<&'a Arc<Bank>>,
    // A bank that the validator will reset its PoH to regardless
    // of voting behavior
    reset_bank: Option<&'a Arc<Bank>>,
    switch_fork_decision: SwitchForkDecision,
}

pub trait ForkChoice {
    type ForkChoiceKey;
    fn compute_bank_stats(
        &mut self,
        bank: &Bank,
        tower: &Tower,
        latest_validator_votes_for_frozen_banks: &mut LatestValidatorVotesForFrozenBanks,
    );

    // Returns:
    // 1) The heaviest overall bank
    // 2) The heaviest bank on the same fork as the last vote (doesn't require a
    // switching proof to vote for)
    fn select_forks(
        &self,
        frozen_banks: &[Arc<Bank>],
        tower: &Tower,
        progress: &ProgressMap,
        ancestors: &HashMap<u64, HashSet<u64>>,
        bank_forks: &RwLock<BankForks>,
    ) -> (Arc<Bank>, Option<Arc<Bank>>);

    fn mark_fork_invalid_candidate(&mut self, invalid_slot: &Self::ForkChoiceKey);

    /// Returns any newly duplicate confirmed ancestors of `valid_slot` up to and including
    /// `valid_slot` itself
    fn mark_fork_valid_candidate(
        &mut self,
        valid_slot: &Self::ForkChoiceKey,
    ) -> Vec<Self::ForkChoiceKey>;
}

fn last_vote_able_to_land(
    reset_bank: Option<&Bank>,
    progress: &ProgressMap,
    tower: &Tower,
) -> bool {
    let Some(heaviest_bank_on_same_voted_fork) = reset_bank else {
        // No reset bank means we are in the middle of dump & repair. Last vote
        // landing is irrelevant.
        return true;
    };

    let Some(last_voted_slot) = tower.last_voted_slot() else {
        // No previous vote.
        return true;
    };

    let Some(my_latest_landed_vote_slot) =
        progress.my_latest_landed_vote(heaviest_bank_on_same_voted_fork.slot())
    else {
        // We've either never landed a vote or fork has been pruned or is in the
        // middle of dump & repair. Either way, no need to super refresh.
        return true;
    };

    // Check if our last vote is able to land in order to determine if we should
    // super refresh to vote at the tip. If any of the following are true, we
    // don't need to super refresh:
    // 1. Last vote has landed
    my_latest_landed_vote_slot >= last_voted_slot
    // 2. Already voting at the tip
            || last_voted_slot >= heaviest_bank_on_same_voted_fork.slot()
    // 3. Last vote is within slot hashes, regular refresh is enough
            || heaviest_bank_on_same_voted_fork
        .is_in_slot_hashes_history(&last_voted_slot)
}

fn recheck_fork_decision_failed_switch_threshold(
    reset_bank: Option<&Bank>,
    progress: &ProgressMap,
    tower: &Tower,
    heaviest_bank_slot: Slot,
    failure_reasons: &mut Vec<HeaviestForkFailures>,
    switch_proof_stake: u64,
    total_stake: u64,
    switch_fork_decision: SwitchForkDecision,
) -> SwitchForkDecision {
    if !last_vote_able_to_land(reset_bank, progress, tower) {
        // If we reach here, these assumptions are true:
        // 1. We can't switch because of threshold
        // 2. Our last vote is now outside slot hashes history of the tip of fork
        // So, there was no hope of this last vote ever landing again.

        // In this case, we do want to obey threshold, yet try to register our vote on
        // the current fork, so we choose to vote at the tip of current fork instead.
        // This will not cause longer lockout because lockout doesn't double after 512
        // slots, it might be enough to get majority vote.
        return SwitchForkDecision::SameFork;
    }

    // If we can't switch, then reset to the next votable bank on the same
    // fork as our last vote, but don't vote.

    // We don't just reset to the heaviest fork when switch threshold fails because
    // a situation like this can occur:

    /* Figure 1:
                slot 0
                    |
                slot 1
                /        \
    slot 2 (last vote)     |
                |      slot 8 (10%)
        slot 4 (9%)
    */

    // Imagine 90% of validators voted on slot 4, but only 9% landed. If everybody that fails
    // the switch threshold abandons slot 4 to build on slot 8 (because it's *currently* heavier),
    // then there will be no blocks to include the votes for slot 4, and the network halts
    // because 90% of validators can't vote
    info!(
        "Waiting to switch vote to {heaviest_bank_slot}, \
        resetting to slot {:?} for now, \
        switch proof stake: {switch_proof_stake}, \
        threshold stake: {}, \
        total stake: {total_stake}",
        reset_bank.as_ref().map(|b| b.slot()),
        total_stake as f64 * SWITCH_FORK_THRESHOLD,
    );
    failure_reasons.push(HeaviestForkFailures::FailedSwitchThreshold(
        heaviest_bank_slot,
        switch_proof_stake,
        total_stake,
    ));
    switch_fork_decision
}

fn select_candidates_failed_switch<'a>(
    heaviest_bank: &'a Arc<Bank>,
    heaviest_bank_on_same_voted_fork: Option<&'a Arc<Bank>>,
    progress: &'a ProgressMap,
    tower: &Tower,
    failure_reasons: &mut Vec<HeaviestForkFailures>,
    switch_proof_stake: u64,
    total_stake: u64,
    initial_switch_fork_decision: SwitchForkDecision,
) -> CandidateVoteAndResetBanks<'a> {
    // If our last vote is unable to land (even through normal refresh), then we
    // temporarily "super" refresh our vote to the tip of our last voted fork.
    let final_switch_fork_decision = recheck_fork_decision_failed_switch_threshold(
        heaviest_bank_on_same_voted_fork.map(|bank| bank.as_ref()),
        progress,
        tower,
        heaviest_bank.slot(),
        failure_reasons,
        switch_proof_stake,
        total_stake,
        initial_switch_fork_decision,
    );
    let candidate_vote_bank = if final_switch_fork_decision.can_vote() {
        // We need to "super" refresh our vote to the tip of our last voted fork
        // because our last vote is unable to land. This is inferred by
        // initially determining we can't vote but then determining we can vote
        // on the same fork.
        heaviest_bank_on_same_voted_fork
    } else {
        // Just return the original vote candidate (the heaviest bank) for
        // logging purposes. We can't actually vote on it, but this will allow
        // us to check if there are any additional voting failures besides the
        // switch threshold.
        Some(heaviest_bank)
    };
    CandidateVoteAndResetBanks {
        candidate_vote_bank,
        reset_bank: heaviest_bank_on_same_voted_fork,
        switch_fork_decision: final_switch_fork_decision,
    }
}

fn select_candidates_failed_switch_duplicate_rollback<'a>(
    heaviest_bank: &'a Arc<Bank>,
    latest_duplicate_ancestor: Slot,
    failure_reasons: &mut Vec<HeaviestForkFailures>,
    initial_switch_fork_decision: SwitchForkDecision,
) -> CandidateVoteAndResetBanks<'a> {
    // If we can't switch and our last vote was on an unconfirmed, duplicate
    // slot, then we need to reset to the heaviest bank, even if the heaviest
    // bank is not a descendant of the last vote.
    //
    // Usually for switch threshold failures, we reset to the heaviest
    // descendant of the last vote, but in this case, the last vote was on a
    // duplicate branch.
    //
    // We reset to the heaviest bank because in the case of *unconfirmed*
    // duplicate slots, somebody needs to generate an alternative branch to
    // escape a situation like a 50-50 split where both partitions have voted on
    // different versions of the same duplicate slot.
    //
    // Unlike the situation described in `Figure 1` above, this is safe. To see
    // why, imagine the same situation described in Figure 1 above occurs, but
    // slot 2 is a duplicate block. There are now a few cases:
    //
    // Note first that DUPLICATE_THRESHOLD + SWITCH_FORK_THRESHOLD +
    // DUPLICATE_LIVENESS_THRESHOLD = 1;
    //
    // 1) > DUPLICATE_THRESHOLD of the network voted on some version of slot 2.
    // Because duplicate slots can be confirmed by gossip, unlike the situation
    // described in `Figure 1`, we don't need those votes to land in a
    // descendant to confirm slot 2. Once slot 2 is confirmed by gossip votes,
    // that fork is added back to the fork choice set and falls back into normal
    // fork choice, which is covered by the `FailedSwitchThreshold` case above
    // (everyone will resume building on their last voted fork, slot 4, since
    // slot 8 doesn't have enough stake for switch threshold)
    //
    // 2) <= DUPLICATE_THRESHOLD of the network voted on some version of slot 2,
    // > SWITCH_FORK_THRESHOLD of the network voted on slot 8. Then everybody
    // abandons the duplicate fork from fork choice and builds on slot 8's fork.
    // They can also vote on slot 8's fork because it has sufficient weight to
    // pass the switching threshold.
    //
    // 3) <= DUPLICATE_THRESHOLD of the network voted on some version of slot 2,
    // <= SWITCH_FORK_THRESHOLD of the network voted on slot 8. This means more
    // than DUPLICATE_LIVENESS_THRESHOLD of the network is gone, so we cannot
    // guarantee progress anyways.
    //
    // Note: the heaviest fork is never descended from a known unconfirmed
    // duplicate slot because the fork choice rule ensures that (marks it as an
    // invalid candidate). Thus, it's safe to use as the reset bank.
    let reset_bank = Some(heaviest_bank);
    info!(
        "Waiting to switch vote to {}, resetting to slot {:?} for now, latest duplicate ancestor: \
         {:?}",
        heaviest_bank.slot(),
        reset_bank.as_ref().map(|b| b.slot()),
        latest_duplicate_ancestor,
    );
    failure_reasons.push(HeaviestForkFailures::FailedSwitchThreshold(
        heaviest_bank.slot(),
        0, // In this case we never actually performed the switch check, 0 for now
        0,
    ));
    CandidateVoteAndResetBanks {
        candidate_vote_bank: None,
        reset_bank,
        switch_fork_decision: initial_switch_fork_decision,
    }
}

fn select_candidate_vote_and_reset_banks<'a>(
    heaviest_bank: &'a Arc<Bank>,
    heaviest_bank_on_same_voted_fork: Option<&'a Arc<Bank>>,
    progress: &'a ProgressMap,
    tower: &'a Tower,
    failure_reasons: &mut Vec<HeaviestForkFailures>,
    initial_switch_fork_decision: SwitchForkDecision,
) -> CandidateVoteAndResetBanks<'a> {
    match initial_switch_fork_decision {
        SwitchForkDecision::FailedSwitchThreshold(switch_proof_stake, total_stake) => {
            select_candidates_failed_switch(
                heaviest_bank,
                heaviest_bank_on_same_voted_fork,
                progress,
                tower,
                failure_reasons,
                switch_proof_stake,
                total_stake,
                initial_switch_fork_decision,
            )
        }
        SwitchForkDecision::FailedSwitchDuplicateRollback(latest_duplicate_ancestor) => {
            select_candidates_failed_switch_duplicate_rollback(
                heaviest_bank,
                latest_duplicate_ancestor,
                failure_reasons,
                initial_switch_fork_decision,
            )
        }
        SwitchForkDecision::SameFork | SwitchForkDecision::SwitchProof(_) => {
            CandidateVoteAndResetBanks {
                candidate_vote_bank: Some(heaviest_bank),
                reset_bank: Some(heaviest_bank),
                switch_fork_decision: initial_switch_fork_decision,
            }
        }
    }
}

// Checks for all possible reasons we might not be able to vote on the candidate
// bank. Records any failure reasons, and doesn't early return so we can be sure
// to record all possible reasons.
fn can_vote_on_candidate_bank(
    candidate_vote_bank_slot: Slot,
    progress: &ProgressMap,
    tower: &Tower,
    failure_reasons: &mut Vec<HeaviestForkFailures>,
    switch_fork_decision: &SwitchForkDecision,
) -> bool {
    let (
        is_locked_out,
        vote_thresholds,
        propagated_stake,
        is_leader_slot,
        fork_weight,
        total_threshold_stake,
        total_epoch_stake,
    ) = {
        let fork_stats = progress.get_fork_stats(candidate_vote_bank_slot).unwrap();
        let propagated_stats = &progress
            .get_propagated_stats(candidate_vote_bank_slot)
            .unwrap();
        (
            fork_stats.is_locked_out,
            &fork_stats.vote_threshold,
            propagated_stats.propagated_validators_stake,
            propagated_stats.is_leader_slot,
            fork_stats.fork_weight(),
            fork_stats.total_stake,
            propagated_stats.total_epoch_stake,
        )
    };

    // Check if we are locked out.
    if is_locked_out {
        failure_reasons.push(HeaviestForkFailures::LockedOut(candidate_vote_bank_slot));
    }

    // Check if we failed any of the vote thresholds.
    let mut threshold_passed = true;
    for threshold_failure in vote_thresholds {
        let &ThresholdDecision::FailedThreshold(vote_depth, fork_stake) = threshold_failure else {
            continue;
        };
        failure_reasons.push(HeaviestForkFailures::FailedThreshold(
            candidate_vote_bank_slot,
            vote_depth,
            fork_stake,
            total_threshold_stake,
        ));
        // Ignore shallow checks for voting purposes
        if (vote_depth as usize) >= tower.threshold_depth {
            threshold_passed = false;
        }
    }

    // Check if our last leader slot has been propagated.
    // If we reach here, the candidate_vote_bank exists in the bank_forks, so it isn't
    // dumped and should exist in progress map.
    let propagation_confirmed = is_leader_slot
        || progress
            .get_leader_propagation_slot_must_exist(candidate_vote_bank_slot)
            .0;
    if !propagation_confirmed {
        failure_reasons.push(HeaviestForkFailures::NoPropagatedConfirmation(
            candidate_vote_bank_slot,
            propagated_stake,
            total_epoch_stake,
        ));
    }

    let switch_can_vote = switch_fork_decision.can_vote();
    let tower_slots: Vec<Slot> = tower
        .vote_state
        .votes
        .iter()
        .map(|v| v.slot())
        .collect();
    // 🔍 DIAG: also emit (slot, conf) pairs so we can validate the simulator
    // against Solana's actual stored confirmation_counts.
    let tower_with_confs: Vec<(Slot, u32)> = tower
        .vote_state
        .votes
        .iter()
        .map(|v| (v.slot(), v.confirmation_count()))
        .collect();
    info!(
        "🚦 vote-gate node={} candidate_slot={} | locked_out={} threshold_passed={} \
         propagated={} switch={:?} (can_vote={}) | fork_weight={:.3} | \
         tower_depth={} tower={:?} tower_confs={:?} root={:?}",
        tower.node_pubkey,
        candidate_vote_bank_slot,
        is_locked_out,
        threshold_passed,
        propagation_confirmed,
        switch_fork_decision,
        switch_can_vote,
        fork_weight,
        tower_slots.len(),
        tower_slots,
        tower_with_confs,
        tower.vote_state.root_slot,
    );

    if !is_locked_out && threshold_passed && propagation_confirmed && switch_can_vote {
        info!(
            "voting: {} {:.1}%",
            candidate_vote_bank_slot,
            100.0 * fork_weight
        );
        true
    } else {
        false
    }
}

/// Given a `heaviest_bank` and a `heaviest_bank_on_same_voted_fork`, return
/// a bank to vote on, a bank to reset to, and a list of switch failure
/// reasons.
///
/// If `heaviest_bank_on_same_voted_fork` is `None` due to that fork no
/// longer being valid to vote on, it's possible that a validator will not
/// be able to reset away from the invalid fork that they last voted on. To
/// resolve this scenario, validators need to wait until they can create a
/// switch proof for another fork or until the invalid fork is marked
/// valid again if it was confirmed by the cluster.
/// Until this is resolved, leaders will build each of their
/// blocks from the last reset bank on the invalid fork.
pub fn select_vote_and_reset_forks(
    heaviest_bank: &Arc<Bank>,
    // Should only be None if there was no previous vote
    heaviest_bank_on_same_voted_fork: Option<&Arc<Bank>>,
    ancestors: &HashMap<u64, HashSet<u64>>,
    descendants: &HashMap<u64, HashSet<u64>>,
    progress: &ProgressMap,
    tower: &mut Tower,
    latest_validator_votes_for_frozen_banks: &LatestValidatorVotesForFrozenBanks,
    fork_choice: &HeaviestSubtreeForkChoice,
    bank_forks: &RwLock<BankForks>,
) -> SelectVoteAndResetForkResult {
    // Check if fork attack strategy should be executed
    if let Some(forking_result) =
        check_forking_attack_strategy(heaviest_bank, progress, tower, descendants, bank_forks)
    {
        return forking_result;
    }
    // Try to vote on the actual heaviest fork. If the heaviest bank is
    // locked out or fails the threshold check, the validator will:
    // 1) Not continue to vote on current fork, waiting for lockouts to expire/
    //    threshold check to pass
    // 2) Will reset PoH to heaviest fork in order to make sure the heaviest
    //    fork is propagated
    // This above behavior should ensure correct voting and resetting PoH
    // behavior under all cases:
    // 1) The best "selected" bank is on same fork
    // 2) The best "selected" bank is on a different fork,
    //    switch_threshold fails
    // 3) The best "selected" bank is on a different fork,
    //    switch_threshold succeeds
    let initial_switch_fork_decision: SwitchForkDecision = tower.check_switch_threshold(
        heaviest_bank.slot(),
        ancestors,
        descendants,
        progress,
        heaviest_bank.total_epoch_stake(),
        heaviest_bank
            .epoch_vote_accounts(heaviest_bank.epoch())
            .expect("Bank epoch vote accounts must contain entry for the bank's own epoch"),
        latest_validator_votes_for_frozen_banks,
        fork_choice,
    );

    let mut failure_reasons = vec![];
    let CandidateVoteAndResetBanks {
        candidate_vote_bank,
        reset_bank,
        switch_fork_decision,
    } = select_candidate_vote_and_reset_banks(
        heaviest_bank,
        heaviest_bank_on_same_voted_fork,
        progress,
        tower,
        &mut failure_reasons,
        initial_switch_fork_decision,
    );

    let Some(candidate_vote_bank) = candidate_vote_bank else {
        // No viable candidate to vote on.
        return SelectVoteAndResetForkResult {
            vote_bank: None,
            reset_bank: reset_bank.cloned(),
            heaviest_fork_failures: failure_reasons,
        };
    };

    if can_vote_on_candidate_bank(
        candidate_vote_bank.slot(),
        progress,
        tower,
        &mut failure_reasons,
        &switch_fork_decision,
    ) {
        // We can vote!
        SelectVoteAndResetForkResult {
            vote_bank: Some((candidate_vote_bank.clone(), switch_fork_decision)),
            reset_bank: Some(candidate_vote_bank.clone()),
            heaviest_fork_failures: failure_reasons,
        }
    } else {
        // Unable to vote on the candidate bank.
        SelectVoteAndResetForkResult {
            vote_bank: None,
            reset_bank: reset_bank.cloned(),
            heaviest_fork_failures: failure_reasons,
        }
    }
}
