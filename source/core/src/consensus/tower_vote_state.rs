use {
    solana_clock::Slot,
    solana_vote::vote_state_view::VoteStateView,
    solana_vote_program::vote_state::{Lockout, VoteState, VoteState1_14_11, MAX_LOCKOUT_HISTORY},
    std::collections::VecDeque,
};

#[derive(Clone, Debug, PartialEq, Default)]
pub struct TowerVoteState {
    pub votes: VecDeque<Lockout>,
    pub root_slot: Option<Slot>,
}

impl TowerVoteState {
    pub fn tower(&self) -> Vec<Slot> {
        self.votes.iter().map(|v| v.slot()).collect()
    }

    pub fn last_lockout(&self) -> Option<&Lockout> {
        self.votes.back()
    }

    pub fn last_voted_slot(&self) -> Option<Slot> {
        self.last_lockout().map(|v| v.slot())
    }

    pub fn nth_recent_lockout(&self, position: usize) -> Option<&Lockout> {
        self.votes
            .len()
            .checked_sub(position.saturating_add(1))
            .and_then(|pos| self.votes.get(pos))
    }

    pub fn process_next_vote_slot(&mut self, next_vote_slot: Slot) {
        // Ignore votes for slots earlier than we already have votes for
        if self
            .last_voted_slot()
            .is_some_and(|last_voted_slot| next_vote_slot <= last_voted_slot)
        {
            return;
        }

        self.pop_expired_votes(next_vote_slot);

        // Once the stack is full, pop the oldest lockout and distribute rewards
        if self.votes.len() == MAX_LOCKOUT_HISTORY {
            let rooted_vote = self.votes.pop_front().unwrap();
            self.root_slot = Some(rooted_vote.slot());
        }
        self.votes.push_back(Lockout::new(next_vote_slot));
        self.double_lockouts();
    }

    // Pop all recent votes that are not locked out at the next vote slot.  This
    // allows validators to switch forks once their votes for another fork have
    // expired. This also allows validators continue voting on recent blocks in
    // the same fork without increasing lockouts.
    fn pop_expired_votes(&mut self, next_vote_slot: Slot) {
        while let Some(vote) = self.last_lockout() {
            if !vote.is_locked_out_at_slot(next_vote_slot) {
                self.votes.pop_back();
            } else {
                break;
            }
        }
    }

    fn double_lockouts(&mut self) {
        let stack_depth = self.votes.len();
        for (i, v) in self.votes.iter_mut().enumerate() {
            // Don't increase the lockout for this vote until we get more confirmations
            // than the max number of confirmations this vote has seen
            if stack_depth >
                i.checked_add(v.confirmation_count() as usize)
                    .expect("`confirmation_count` and tower_size should be bounded by `MAX_LOCKOUT_HISTORY`")
            {
                v.increase_confirmation_count(1);
            }
        }
    }
}

impl From<VoteState> for TowerVoteState {
    fn from(vote_state: VoteState) -> Self {
        let VoteState {
            votes, root_slot, ..
        } = vote_state;

        Self {
            votes: votes
                .into_iter()
                .map(|landed_vote| landed_vote.into())
                .collect(),
            root_slot,
        }
    }
}

impl From<VoteState1_14_11> for TowerVoteState {
    fn from(vote_state: VoteState1_14_11) -> Self {
        let VoteState1_14_11 {
            votes, root_slot, ..
        } = vote_state;

        Self { votes, root_slot }
    }
}

impl From<&VoteStateView> for TowerVoteState {
    fn from(vote_state: &VoteStateView) -> Self {
        Self {
            votes: vote_state.votes_iter().collect(),
            root_slot: vote_state.root_slot(),
        }
    }
}

impl From<TowerVoteState> for VoteState1_14_11 {
    fn from(vote_state: TowerVoteState) -> Self {
        let TowerVoteState { votes, root_slot } = vote_state;

        VoteState1_14_11 {
            votes,
            root_slot,
            ..Self::default()
        }
    }
}

#[cfg(test)]
mod tests {
    use {super::*, solana_vote_program::vote_state::INITIAL_LOCKOUT, std::collections::VecDeque};

    fn check_lockouts(vote_state: &TowerVoteState) {
        for (i, vote) in vote_state.votes.iter().enumerate() {
            let num_votes = vote_state
                .votes
                .len()
                .checked_sub(i)
                .expect("`i` is less than `vote_state.votes.len()`");
            assert_eq!(vote.lockout(), INITIAL_LOCKOUT.pow(num_votes as u32) as u64);
        }
    }

    #[test]
    fn test_basic_vote_state() {
        let mut vote_state = TowerVoteState::default();

        // Process initial vote
        vote_state.process_next_vote_slot(1);
        assert_eq!(vote_state.votes.len(), 1);
        assert_eq!(vote_state.votes[0].slot(), 1);
        assert_eq!(vote_state.votes[0].confirmation_count(), 1);
        assert_eq!(vote_state.root_slot, None);

        // Process second vote
        vote_state.process_next_vote_slot(2);
        assert_eq!(vote_state.votes.len(), 2);
        assert_eq!(vote_state.votes[0].slot(), 1);
        assert_eq!(vote_state.votes[0].confirmation_count(), 2);
        assert_eq!(vote_state.votes[1].slot(), 2);
        assert_eq!(vote_state.votes[1].confirmation_count(), 1);
    }

    #[test]
    fn test_vote_lockout() {
        let mut vote_state = TowerVoteState::default();

        // Fill up the vote history
        for i in 0..(MAX_LOCKOUT_HISTORY + 1) {
            vote_state.process_next_vote_slot(i as u64);
        }

        // Verify the earliest vote was popped and became the root
        assert_eq!(vote_state.votes.len(), MAX_LOCKOUT_HISTORY);
        assert_eq!(vote_state.root_slot, Some(0));
        check_lockouts(&vote_state);

        // Verify lockout counts are correct
        for (i, vote) in vote_state.votes.iter().enumerate() {
            let expected_count = MAX_LOCKOUT_HISTORY - i;
            assert_eq!(vote.confirmation_count(), expected_count as u32);
        }

        // One more vote that confirms the entire stack,
        // the root_slot should change to the
        // second vote
        let top_vote = vote_state.votes.front().unwrap().slot();
        let slot = vote_state.last_lockout().unwrap().last_locked_out_slot();
        vote_state.process_next_vote_slot(slot);
        assert_eq!(Some(top_vote), vote_state.root_slot);

        // Expire everything except the first vote
        let slot = vote_state.votes.front().unwrap().last_locked_out_slot();
        vote_state.process_next_vote_slot(slot);
        // First vote and new vote are both stored for a total of 2 votes
        assert_eq!(vote_state.votes.len(), 2);
    }

    #[test]
    fn test_vote_double_lockout_after_expiration() {
        let mut vote_state = TowerVoteState::default();

        for i in 0..3 {
            vote_state.process_next_vote_slot(i as u64);
        }

        check_lockouts(&vote_state);

        // Expire the third vote (which was a vote for slot 2). The height of the
        // vote stack is unchanged, so none of the previous votes should have
        // doubled in lockout
        vote_state.process_next_vote_slot((2 + INITIAL_LOCKOUT + 1) as u64);
        check_lockouts(&vote_state);

        // Vote again, this time the vote stack depth increases, so the votes should
        // double for everybody
        vote_state.process_next_vote_slot((2 + INITIAL_LOCKOUT + 2) as u64);
        check_lockouts(&vote_state);

        // Vote again, this time the vote stack depth increases, so the votes should
        // double for everybody
        vote_state.process_next_vote_slot((2 + INITIAL_LOCKOUT + 3) as u64);
        check_lockouts(&vote_state);
    }

    #[test]
    fn test_expire_multiple_votes() {
        let mut vote_state = TowerVoteState::default();

        for i in 0..3 {
            vote_state.process_next_vote_slot(i as u64);
        }

        assert_eq!(vote_state.votes[0].confirmation_count(), 3);

        // Expire the second and third votes
        let expire_slot = vote_state.votes[1].slot() + vote_state.votes[1].lockout() + 1;
        vote_state.process_next_vote_slot(expire_slot);
        assert_eq!(vote_state.votes.len(), 2);

        // Check that the old votes expired
        assert_eq!(vote_state.votes[0].slot(), 0);
        assert_eq!(vote_state.votes[1].slot(), expire_slot);

        // Process one more vote
        vote_state.process_next_vote_slot(expire_slot + 1);

        // Confirmation count for the older first vote should remain unchanged
        assert_eq!(vote_state.votes[0].confirmation_count(), 3);

        // The later votes should still have increasing confirmation counts
        assert_eq!(vote_state.votes[1].confirmation_count(), 2);
        assert_eq!(vote_state.votes[2].confirmation_count(), 1);
    }

    #[test]
    fn test_multiple_root_progress() {
        let mut vote_state = TowerVoteState::default();

        // Add enough votes to create first root
        for i in 0..(MAX_LOCKOUT_HISTORY + 1) {
            vote_state.process_next_vote_slot(i as u64);
        }
        assert_eq!(vote_state.root_slot, Some(0));

        // Add more votes to advance root
        vote_state.process_next_vote_slot(MAX_LOCKOUT_HISTORY as u64 + 1);
        assert_eq!(vote_state.root_slot, Some(1));

        vote_state.process_next_vote_slot(MAX_LOCKOUT_HISTORY as u64 + 2);
        assert_eq!(vote_state.root_slot, Some(2));
    }

    #[test]
    fn test_duplicate_vote() {
        let mut vote_state = TowerVoteState::default();

        // Process initial votes
        vote_state.process_next_vote_slot(1);
        vote_state.process_next_vote_slot(2);

        // Try duplicate vote
        vote_state.process_next_vote_slot(1);

        // Verify the vote state (duplicate should not affect anything)
        assert_eq!(vote_state.votes.len(), 2);
        assert_eq!(vote_state.votes[0].slot(), 1);
        assert_eq!(vote_state.votes[1].slot(), 2);

        // Try duplicate vote
        vote_state.process_next_vote_slot(2);

        // Verify the vote state (duplicate should not affect anything)
        assert_eq!(vote_state.votes.len(), 2);
        assert_eq!(vote_state.votes[0].slot(), 1);
        assert_eq!(vote_state.votes[1].slot(), 2);
    }

    #[test]
    fn test_vote_state_roots() {
        let mut vote_state = TowerVoteState {
            votes: VecDeque::new(),
            root_slot: Some(5), // Start with existing root
        };

        // Add votes after root
        vote_state.process_next_vote_slot(6);
        vote_state.process_next_vote_slot(7);

        // Verify votes after root are tracked
        assert_eq!(vote_state.votes.len(), 2);
        assert_eq!(vote_state.votes[0].slot(), 6);
        assert_eq!(vote_state.votes[1].slot(), 7);
        assert_eq!(vote_state.root_slot, Some(5));

        // Fill up vote history to advance root
        for i in 8..=(MAX_LOCKOUT_HISTORY as u64 + 8) {
            vote_state.process_next_vote_slot(i);
        }

        // Verify root has advanced
        assert!(vote_state.root_slot.unwrap() > 5);
    }

    /// 1:1 simulation of H1's tower evolution during the chain-hijack attack.
    ///
    /// Drives `TowerVoteState::process_next_vote_slot` with H1's actual vote
    /// sequence captured from `test_chain_hijack_attack_phase1_through_phase3`,
    /// then asserts depth/root match the production log at key moments.
    ///
    /// Run with:
    ///   cargo test -p solana-core --lib simulate_h1_tower -- --nocapture
    #[test]
    fn simulate_h1_tower_during_chain_hijack() {
        // H1's vote sequence (slot only) extracted from production logs.
        let votes: &[u64] = &[
            // pre-fork
            1, 2, 3, 8, 9, 10, 11, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27,
            28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 45,
            46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60, 61, 62, 63,
            64, 65, 66, 67, 68, 69, 70, 71, 72, 73, 74, 75, 76, 77, 78, 79, 80, 81,
            82, 83, 84, 85, 86, 87, 88, 89, 90, 91, 92, 93, 94, 95,
            // shared / chain-A root
            96, 97, 98,
            // chain A
            102, 103, 112, 113, 114, 115, 124, 125, 126, 127, 136, 137, 138, 139,
            148, 149, 150, 160, 161, 162, 163, 172, 173, 174, 175, 184, 185, 186,
            196, 197, 198, 199, 208, 209, 210, 211, 220, 221, 222, 223, 232, 233,
            234, 244, 245, 246, 247, 256, 257, 258, 259, 268, 269, 270,
            // chain C (post-switch)
            277, 278, 279, 280, 281, 282, 283, 284, 285, 286, 287, 292, 293, 294,
            295, 296, 297, 298, 299, 304, 305, 306, 307, 308, 309, 310, 311, 316,
            317, 318, 319, 320, 321, 322, 323, 328, 329, 330, 331, 332, 333, 334,
            335, 340, 341, 342, 343, 344, 345, 346, 347, 352, 353, 354, 355, 356,
            357, 358, 359, 364, 365, 366, 367, 368, 369, 370, 371, 376, 377, 378,
            379, 380, 381, 382, 383, 388, 389, 390, 391, 392, 393, 394, 395,
        ];

        // (slot, expected_depth, expected_root_or_none) sampled from log.
        let checkpoints: &[(u64, usize, Option<u64>)] = &[
            (1, 1, None),
            (3, 3, None),
            (8, 2, None),       // gap 3->8 pops 2,3
            (43, 31, None),     // tower hits MAX
            (44, 31, Some(1)),  // first bottom-pop -> root advances
            (45, 31, Some(8)),  // root jumps because slot 2..7 weren't in tower
            (98, 31, Some(67)), // chain-A root vote
            (102, 30, Some(67)), // pop_expired removes 97 & 98
            (103, 31, Some(67)),
            (112, 28, Some(67)), // gap pops 103,102,96,95
            (115, 31, Some(67)),
            (124, 29, Some(67)), // root no longer advances during chain-A
            (139, 31, Some(69)),
            (270, 31, Some(69)), // root frozen at 69 throughout chain-A
            (277, 25, Some(69)), // SWITCH: 6 chain-A votes pruned
            (283, 31, Some(69)),
            (284, 31, Some(70)), // root finally advances on chain-C
            (340, 30, Some(280)),
            (395, 31, Some(340)),
        ];

        let mut state = TowerVoteState::default();
        let mut iter = checkpoints.iter().peekable();

        for &slot in votes {
            state.process_next_vote_slot(slot);

            // Pretty-print every vote.
            let tower_repr: Vec<String> = state
                .votes
                .iter()
                .map(|v| format!("{}|c{}", v.slot(), v.confirmation_count()))
                .collect();
            println!(
                "vote={:>4} root={:>5} depth={:>2}  tower=[{}]",
                slot,
                state
                    .root_slot
                    .map(|s| s.to_string())
                    .unwrap_or_else(|| "-".into()),
                state.votes.len(),
                tower_repr.join(", ")
            );

            // Verify against log checkpoints.
            if let Some(&&(expected_slot, expected_depth, expected_root)) = iter.peek() {
                if expected_slot == slot {
                    assert_eq!(
                        state.votes.len(),
                        expected_depth,
                        "depth mismatch at vote={slot}: got {}, expected {}",
                        state.votes.len(),
                        expected_depth
                    );
                    assert_eq!(
                        state.root_slot, expected_root,
                        "root mismatch at vote={slot}: got {:?}, expected {:?}",
                        state.root_slot, expected_root
                    );
                    iter.next();
                }
            }
        }

        assert!(
            iter.peek().is_none(),
            "not all checkpoints consumed: {:?}",
            iter.collect::<Vec<_>>()
        );
    }

    // ============================================================
    // Phase 3 trigger probability simulation
    // ============================================================
    //
    // Model:
    //   - 3 nodes: attacker(33%), H1(35%), H2(33%)
    //   - 4-slot leader windows; per-window leader chosen by stake
    //   - attacker as leader -> extends chain C (chain_c_tip = slot)
    //   - H1 as leader      -> H1 votes that slot (process_next_vote_slot)
    //   - H2 as leader      -> no-op
    //
    // Trigger (Phase 3) at end of an attacker window:
    //   C1: this 4-slot window's leader is attacker
    //   C2: chain_c_tip > max over H1.tower of (slot + 2^conf)
    //
    // Run with:
    //   cargo test -p solana-core --lib phase3_single_trial -- --nocapture

    /// Simple deterministic LCG so we don't need extra deps.
    fn lcg_next(state: &mut u64) -> u64 {
        *state = state
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        *state >> 33
    }

    #[derive(Clone, Copy, Debug, PartialEq)]
    enum Leader {
        Attacker,
        H1,
        H2,
    }

    fn pick_leader(state: &mut u64) -> Leader {
        // stakes: 33 / 35 / 33 (treated as raw weights, sum=101)
        let r = lcg_next(state) % 101;
        if r < 33 {
            Leader::Attacker
        } else if r < 33 + 35 {
            Leader::H1
        } else {
            Leader::H2
        }
    }

    /// max(slot + 2^conf) over chain-A-only votes (slot >= fork_point).
    /// Pre-fork votes are chain-C ancestors and don't block switching.
    fn max_lockout_slot_post_fork(tower: &TowerVoteState, fork_point: u64) -> u64 {
        tower
            .votes
            .iter()
            .filter(|v| v.slot() >= fork_point)
            .map(|v| v.slot() + (1u64 << v.confirmation_count() as u64))
            .max()
            .unwrap_or(0)
    }

    #[derive(Default, Debug)]
    struct TrialOutcome {
        seed: u64,
        triggered_at_window: Option<u64>,
        final_chain_c_tip: i64,
        final_max_lockout: u64,
        h1_votes: Vec<u64>,
        attacker_slots: Vec<u64>,
        leaders: Vec<(u64, Leader)>, // (window_start, leader)
        final_tower: Vec<(u64, u32)>, // (slot, conf)
        // (window_start, chain_c_tip, max_lockout) at every attacker window
        // where H1 already has post-fork votes.
        attacker_window_trace: Vec<(u64, i64, u64)>,
    }

    fn run_phase3_trial(
        seed: u64,
        warmup_slots: u64,
        post_fork_slots: u64,
    ) -> TrialOutcome {
        let mut rng_state = seed.wrapping_add(0xdeadbeef);
        let mut tower = TowerVoteState::default();
        let fork_point = warmup_slots; // chain C / chain A split here
        let mut chain_c_tip: i64 = -1;
        let mut out = TrialOutcome {
            seed,
            ..Default::default()
        };

        // ---- Warmup (slot 0 .. fork_point): no chain C, no trigger check.
        // H1 builds a normal tower from its leader windows.
        let mut window_start = 0u64;
        while window_start < warmup_slots {
            let leader = pick_leader(&mut rng_state);
            out.leaders.push((window_start, leader));
            for offset in 0..4 {
                let slot = window_start + offset;
                if slot >= warmup_slots {
                    break;
                }
                if leader == Leader::H1 {
                    tower.process_next_vote_slot(slot);
                    out.h1_votes.push(slot);
                }
            }
            window_start += 4;
        }

        // ---- Phase 2 (slot fork_point .. fork_point + post_fork_slots):
        // Chain C grows on attacker windows; H1 keeps voting its own slots.
        let end = fork_point + post_fork_slots;
        while window_start < end {
            let leader = pick_leader(&mut rng_state);
            out.leaders.push((window_start, leader));
            for offset in 0..4 {
                let slot = window_start + offset;
                if slot >= end {
                    break;
                }
                match leader {
                    Leader::Attacker => {
                        chain_c_tip = slot as i64;
                        out.attacker_slots.push(slot);
                    }
                    Leader::H1 => {
                        tower.process_next_vote_slot(slot);
                        out.h1_votes.push(slot);
                    }
                    Leader::H2 => {}
                }
            }

            // Only check trigger once H1 has at least one post-fork vote.
            let has_post_fork_h1_vote = tower.votes.iter().any(|v| v.slot() >= fork_point);
            if leader == Leader::Attacker && has_post_fork_h1_vote {
                let ml = max_lockout_slot_post_fork(&tower, fork_point);
                out.attacker_window_trace.push((window_start, chain_c_tip, ml));
                if chain_c_tip > ml as i64 {
                    out.triggered_at_window = Some(window_start);
                    out.final_chain_c_tip = chain_c_tip;
                    out.final_max_lockout = ml;
                    out.final_tower = tower
                        .votes
                        .iter()
                        .map(|v| (v.slot(), v.confirmation_count()))
                        .collect();
                    return out;
                }
            }

            window_start += 4;
        }

        out.final_chain_c_tip = chain_c_tip;
        out.final_max_lockout = max_lockout_slot_post_fork(&tower, fork_point);
        out.final_tower = tower
            .votes
            .iter()
            .map(|v| (v.slot(), v.confirmation_count()))
            .collect();
        out
    }

    fn print_trial(label: &str, trial: &TrialOutcome, fork_point: u64) {
        println!("=== {} (seed={}) ===", label, trial.seed);
        println!(
            "warmup_windows={}, post_fork_windows={}, fork_point=slot {}",
            trial.leaders.iter().filter(|(ws, _)| *ws < fork_point).count(),
            trial.leaders.iter().filter(|(ws, _)| *ws >= fork_point).count(),
            fork_point
        );

        let h1_pre: Vec<_> = trial.h1_votes.iter().filter(|s| **s < fork_point).collect();
        let h1_post: Vec<_> = trial
            .h1_votes
            .iter()
            .filter(|s| **s >= fork_point)
            .collect();
        println!(
            "H1 votes: {} pre-fork + {} post-fork = {} total",
            h1_pre.len(),
            h1_post.len(),
            trial.h1_votes.len()
        );
        println!("  pre-fork H1 votes: {:?}", h1_pre);
        println!("  post-fork H1 votes: {:?}", h1_post);
        println!(
            "Attacker leader slots ({} post-fork): {:?}",
            trial.attacker_slots.len(),
            trial.attacker_slots
        );
        println!("Final tower (slot|conf|last_locked):");
        for (s, c) in &trial.final_tower {
            let mark = if *s >= fork_point { "*" } else { " " };
            println!(
                "  {} {} | c{} | ll={}",
                mark,
                s,
                c,
                s + (1u64 << *c as u64)
            );
        }
        println!("  (* = post-fork, counts toward max_lockout)");
        match trial.triggered_at_window {
            Some(w) => println!(
                "✅ TRIGGERED at window {}: chain_c_tip={} > max_lockout={}",
                w, trial.final_chain_c_tip, trial.final_max_lockout
            ),
            None => println!(
                "❌ NO TRIGGER: final chain_c_tip={}, max_lockout={}, gap={}",
                trial.final_chain_c_tip,
                trial.final_max_lockout,
                trial.final_max_lockout as i64 - trial.final_chain_c_tip
            ),
        }
        println!("Attacker-window trace (window | chain_c_tip | max_lockout | gap):");
        let mut min_gap_ever = i128::MAX;
        let mut min_gap_window = 0u64;
        for (ws, tip, ml) in &trial.attacker_window_trace {
            let gap = (*ml as i128) - (*tip as i128);
            println!(
                "  w={:>4} tip={:>4} ml={:>10} gap={}",
                ws, tip, ml, gap
            );
            if gap < min_gap_ever {
                min_gap_ever = gap;
                min_gap_window = *ws;
            }
        }
        println!(
            "  closest call: window {} with gap={} (need gap < 0 to trigger)",
            min_gap_window, min_gap_ever
        );
        println!();
    }

    /// Simulate how a validator's local root (= tower bottom-pop slot)
    /// advances under different voting patterns.
    ///
    /// Recall the rule: bottom-pop fires iff
    ///   1) `pop_expired_votes(next)` removes nothing, AND
    ///   2) `tower.len() == MAX_LOCKOUT_HISTORY (31)` before push.
    ///
    /// Equivalently: top vote's lockout still covers `next` (gap ≤ 2 since
    /// the top vote has conf=1, lockout=2) AND the tower was already full.
    ///
    /// Run with:
    ///   cargo test -p solana-core --lib simulate_root_advance -- --nocapture
    #[test]
    fn simulate_root_advance() {
        // Three voting patterns to compare:
        // (a) Continuous (gap=1):   1, 2, 3, 4, 5, ...   ← each vote may push root
        // (b) 4-burst+8-gap:        1-4, 13-16, 25-28, ...   ← realistic when
        //                           you're leader of every 3rd 4-slot window
        // (c) Single-shot bursts:   only your 4 leader slots, nothing between
        //                           ← realistic when nobody else votes for you

        fn run(label: &str, votes: &[u64]) {
            let mut state = TowerVoteState::default();
            let mut last_root = None;
            let mut root_advances: Vec<(u64, u64)> = vec![]; // (vote_slot, new_root)
            for &v in votes {
                state.process_next_vote_slot(v);
                if state.root_slot != last_root {
                    if let Some(r) = state.root_slot {
                        root_advances.push((v, r));
                    }
                    last_root = state.root_slot;
                }
            }
            println!("--- {} ---", label);
            println!(
                "  votes: {} | final depth: {} | final root: {:?}",
                votes.len(),
                state.votes.len(),
                state.root_slot
            );
            println!("  root advance events: {}", root_advances.len());
            if root_advances.is_empty() {
                println!("    (root never advanced)");
            } else {
                println!(
                    "    first advance: vote={} → root={}",
                    root_advances[0].0, root_advances[0].1
                );
                if let Some(last) = root_advances.last() {
                    println!("    last advance:  vote={} → root={}", last.0, last.1);
                }
            }
            println!();
        }

        // Pattern (a): 60 fully consecutive slots.
        let cont: Vec<u64> = (1..=60).collect();
        run("(a) consecutive 60 votes", &cont);

        // Pattern (b): leader-window-style. 4 consecutive votes then gap=8,
        // continuing to slot 200. (Captures honest validator who gets to
        // vote on its own leader windows once every 3 windows.)
        let mut burst_gap = vec![];
        let mut t: u64 = 1;
        while t <= 200 {
            for j in 0..4 {
                burst_gap.push(t + j);
            }
            t += 12; // 4 voted + 8 skipped
        }
        run("(b) 4-burst + 8-gap (200 slots)", &burst_gap);

        // Pattern (c): single-shot — once we get 4 votes, never vote again.
        run("(c) one 4-burst then silent", &[1, 2, 3, 4]);

        // Pattern (d): full 31-burst — exactly enough to fill tower. First
        // root advance fires on the 32nd push.
        let burst_31: Vec<u64> = (1..=32).collect();
        run("(d) 32 consecutive votes (just past full)", &burst_31);

        // Pattern (e): 31-burst then long gap then resume — the gap kills
        // the next root advance because pop_expired triggers.
        let mut e = vec![];
        e.extend(1..=32u64); // fill + first root advance
        // After this, top is slot 32 with conf=1, lockout to slot 34.
        // Gap to slot 50 → top pop. Then push 50 → no bottom pop.
        e.extend(50..=80);
        run("(e) 32 consecutive + gap=18 + resume", &e);

        // Pattern (f): "H1+H2 each vote one 4-slot window back-to-back"
        // = 8 consecutive votes from a freshly-emptied tower (post-switch).
        run("(f) 8 consecutive from empty tower", &(1..=8u64).collect::<Vec<_>>());

        // Pattern (g): same 8 consecutive but starting from a 25-deep
        // tower (mirrors post-switch state where pop_expired left 25 votes).
        let mut g: Vec<u64> = (1..=25).collect();
        // Long gap so confirms saturate without pop, then 8 consecutive far ahead.
        g.extend(100..=107u64); // 8 consecutive votes
        run("(g) 25 pre-existing + gap + 8 consecutive", &g);

        // Pattern (h): 8 consecutive + 4-slot gap + 8 consecutive (post-phase3 burst+gap mix)
        let mut h: Vec<u64> = (1..=25).collect();
        h.extend(100..=107u64); // first 8-burst
        h.extend(112..=119u64); // next 8-burst after 4-slot gap
        h.extend(124..=131u64); // and another
        run("(h) 25 pre + 8-burst with 4-slot gaps × 3", &h);
    }

    /// Focused: starting from N pre-fork votes (conf saturated by prior
    /// history), how many root advances do we get if validator votes
    /// exactly 8 consecutive new slots (e.g., one H1 leader-window + one
    /// H2 leader-window back-to-back on chain C)?
    #[test]
    fn simulate_post_switch_8_burst() {
        // Build a starting tower that mimics post-switch state: N pre-fork
        // slots with high saturated conf (filled long ago, then a long gap).
        // We synthesize this by voting many earlier slots, then advancing
        // through a long gap so confs ratchet up but no fresh shallow votes
        // remain. Concrete recipe: vote slots 1..=N consecutively, then jump
        // far ahead so any non-saturated top votes get popped.
        fn build_pre_fork_tower(n: usize) -> TowerVoteState {
            let mut state = TowerVoteState::default();
            // First vote 1..=N consecutively to fill some depth.
            for s in 1..=n as u64 {
                state.process_next_vote_slot(s);
            }
            // Now jump well past the lockout end of any low-conf top votes
            // to pop them, simulating the chain-A votes being expired/pruned
            // at switch time. Use a slot far beyond N's natural lockout.
            // For N=25 confs go 25,24,...,1 → top has conf=1, ll=N+2.
            // We jump to a slot 50 beyond N to guarantee popping shallow.
            // But we don't want to actually push that vote in tower; we want
            // the tower to settle with deep votes only.
            //
            // Workaround: just return state as-is; the user's "pre-fork"
            // assumption is the tower's bottom has high conf.
            state
        }

        for &n in &[25u64, 26, 27, 28] {
            let mut state = build_pre_fork_tower(n as usize);
            let pre_depth = state.votes.len();
            let pre_root = state.root_slot;
            let pre_top_slot = state.last_voted_slot().unwrap_or(0);

            // Now 8 consecutive votes on a far-ahead slot range to mimic
            // chain C extension after switch. Gap large to force a pop.
            let chain_c_start = pre_top_slot + 100;
            let mut root_advances: Vec<(u64, u64)> = vec![];
            let mut last_root = pre_root;
            for s in chain_c_start..chain_c_start + 8 {
                state.process_next_vote_slot(s);
                if state.root_slot != last_root {
                    if let Some(r) = state.root_slot {
                        root_advances.push((s, r));
                    }
                    last_root = state.root_slot;
                }
            }

            println!(
                "pre={} (top={}, root={:?}) | 8 votes [{}..{}] → final depth={} root={:?} advances={}",
                pre_depth,
                pre_top_slot,
                pre_root,
                chain_c_start,
                chain_c_start + 7,
                state.votes.len(),
                state.root_slot,
                root_advances.len()
            );
            for (s, r) in &root_advances {
                println!("  root advance at vote={} → root={}", s, r);
            }
        }

        // Also test: pre-fork tower built up over LONG history (which
        // saturates confs more), then switch + 8 chain C votes.
        println!("\n--- with longer pre-fork history (more saturated confs) ---");
        for &n in &[25u64, 28u64] {
            let mut state = TowerVoteState::default();
            // Long consecutive run to ratchet confs up.
            for s in 1..=(n + 50) {
                state.process_next_vote_slot(s);
            }
            // Now tower has 31 slots with deep confs. Trim to N by simulating
            // post-switch pruning: nothing built-in, just observe state and
            // skip simulation since it's at 31 already.
            let pre_depth = state.votes.len();
            let pre_top_slot = state.last_voted_slot().unwrap();
            let pre_root = state.root_slot;
            println!(
                "  long-history setup (n+50={}): depth={} top_slot={} root={:?}",
                n + 50,
                pre_depth,
                pre_top_slot,
                pre_root
            );

            // Force a switch-like pruning: jump way ahead.
            // Top has conf=1 ll=top+2. Need a slot ≥ ll of some deep enough
            // vote to leave only N slots; tricky — easier to artificially
            // shrink by popping a bunch via repeated jumps.
            //
            // Instead: compute the gap needed to leave depth=N.
            // Tower entries from bottom up: confs 31, 30, 29, ..., 1.
            // Vote at depth k from top has conf=k, last_locked = slot + 2^k.
            // To leave bottom N entries, we need to pop top (31-N) entries.
            // Top entry (depth 1) has conf=1 ll=top+2.
            // Entry at depth (31-N) (the (31-N)th from top) has conf=31-N
            // and its slot+2^(31-N) ≥ next_vote means it survives.
            //
            // Pop fires while top's ll < next. So we need next > ll of top
            // entry but ≤ ll of (31-N+1)th entry (the first that should
            // survive).
            //
            // For N=25: pop 6, next > ll(depth 6 vote). Tower bottoms have
            // slot = (n+50)-30..=(n+50). Top is slot (n+50). depth 6 vote
            // is slot (n+50)-5 with conf=6, ll = (n+50)-5+64.
            // Pop the top 6: need next > (n+50)-5+64 ⟹ next > n+109.
            // Pop only 6: next ≤ ll(depth 7) = (n+50)-6+128.
            //
            // For N=25, n=25: next > 134 and ≤ 197.
            let switch_slot = pre_top_slot + 60; // chosen to pop 6 (for N=25 ish)
            let _ = state.process_next_vote_slot(switch_slot);
            let post_switch_depth = state.votes.len();
            let post_switch_root = state.root_slot;
            println!(
                "  after 'switch' jump to {}: depth={} root={:?}",
                switch_slot, post_switch_depth, post_switch_root
            );

            // Now 8 consecutive votes (counting the switch one as #1, we
            // already have 1, so 7 more for "8-burst").
            let mut root_advances: Vec<(u64, u64)> = vec![];
            let mut last_root = post_switch_root;
            for s in switch_slot + 1..switch_slot + 8 {
                state.process_next_vote_slot(s);
                if state.root_slot != last_root {
                    if let Some(r) = state.root_slot {
                        root_advances.push((s, r));
                    }
                    last_root = state.root_slot;
                }
            }
            println!(
                "  after 8 consecutive starting at {}: depth={} root={:?} advances={}",
                switch_slot,
                state.votes.len(),
                state.root_slot,
                root_advances.len()
            );
            for (s, r) in &root_advances {
                println!("    root advance at vote={} → root={}", s, r);
            }
        }
    }

    #[test]
    fn phase3_three_trials() {
        let warmup = 100u64;
        let post_fork = 500u64;
        for seed in 0..3 {
            let trial = run_phase3_trial(seed, warmup, post_fork);
            print_trial(&format!("Trial {}", seed), &trial, warmup);
        }
    }
}
