# Track 4 Research Report: Executive Macro Brain & Full-Autonomy Gameplay Architecture (Python Side)

> **Scope**: Python-side multi-layer control architecture, closed-loop bottleneck optimization, Protocol v0.2 IPC scaling, and Phase 4–6 engineering roadmap for **Jurassic-ai** (JWE1 ACSE Lua Bridge + External Python Planner).
> **Status**: Architecture Specification (ready to integrate Track 1–3 verified JWE1 Lua APIs).

---

## 0. Current Codebase Audit (`v0.1.0` Baseline & Structural Gaps)

An inspection of the existing implementation (`JurassicAIBridge.lua`, `ai/bridge/watcher.py`, `ai/bridge/commands.py`, `ai/emergency/fsm.py`, `ai/optimizer/planner.py`, `ai/layout/solver.py`, `ai/main.py`) surfaces **six concrete architectural gaps** that must be solved before full autonomy is viable:

| # | Location | Observed Limitation | Impact at Full-Autonomy Scale |
| :--- | :--- | :--- | :--- |
| **1** | `ai/bridge/commands.py` + `JurassicAIBridge.lua` | Single-slot `runtime/command.json` overwritten on every `dispatcher.send()`, while Lua polls every `0.5s`. | **Silent command loss**: if Layer 2/3 issues a build/hatchery batch and Layer 0 emits an emergency batch <500ms later, the first batch is overwritten before Lua reads it. |
| **2** | `protocol/command.schema.json` + `JurassicAIBridge.lua` | `issued_at_ms` uses Python Unix epoch ms, while Lua's `_GetPerfMs()` uses Cobra's monotonic performance timer; Lua never checks `ttl_ms`. | **Stale command execution** after game pauses, loading screens, or lag spikes. |
| **3** | `JurassicAIBridge.lua` (`_ExportState`) | Monolithic 1 Hz `api.debug.Trace` JSON dump; currently omits `buildings[]`, `power`, `ratings`, `alerts[]`, `is_paused`. | Adding 50+ buildings, 40+ dinos, and grid masks to a single 1 Hz trace line risks **C++ trace-buffer truncation**, **Lua main-thread GC stutter**, and **150+ MB/hr log bloat**. |
| **4** | `ai/emergency/fsm.py` + `ai/main.py` | Open-loop fire-and-forget: `on_ack` only prints Acks; FSM marks 30s cooldowns even on `rejected (NO_ACU_AVAILABLE)`. | Escaped dinosaurs or damaged power stations can sit unhandled for 30s after a transient vehicle-busy rejection; `_storm_opened_shelters` is lost on restart. |
| **5** | `ai/optimizer/planner.py` + `ai/layout/solver.py` | Offline one-shot generators: `planner.py` ignores existing park dinos/genomes; `solver.py` assumes flat infinite ground (`y=0.0`) with no obstacle/slope checks or build-order dependencies. | Cannot adapt to partial island layouts, terrain rejections, or incremental expansion. |
| **6** | `ai/main.py` | Only wires `LogStateWatcher -> EmergencyReflexFSM -> CommandDispatcher`. | No unified World Model, no multi-layer arbitration, no campaign progression, no division anti-sabotage loop. |

---

## 1. Multi-Layer Control Architecture (4-Layer Hierarchical Executive)

To prevent layers from fighting over cash, vehicles, hatchery slots, or the single `command.json` channel, Jurassic-ai adopts a **Subsumption + Blackboard (WorldModel) Architecture** with strict authority boundaries and a single outbound `TacticalExecutor`.

```mermaid
flowchart TD
    subgraph JWE1["JWE1 Cobra Engine (ACSE Lua Bridge)"]
        LUA_EYE["Rate-Split Exporters<br/>JAI_FAST 1Hz / JAI_DELTA 0.5Hz / JAI_MACRO 0.2Hz / JAI_MAP"]
        LUA_HAND["Command Poller & Executor<br/>runtime/command.json -> JAI_ACK"]
    end

    subgraph PY["Python Executive Brain"]
        WM["Unified WorldModel (Digital Twin)<br/>State Fusion + In-Flight Reservations + EMA Telemetry"]

        L0["Layer 0: Emergency Reflex FSM<br/>(1 Hz, Preemptive, DEFCON State)"]
        L3["Layer 3: Strategic Optimizer<br/>(0.1–0.2 Hz, Bottleneck Scoring + ROI)"]
        L2["Layer 2: Macro Campaign Phase Machine<br/>(Bootstrap -> Cashflow -> 5-Star -> Island Switch)"]
        ARB["Priority Arbiter & Budget Guard<br/>(DEFCON Freeze + Cash Floor + Lock Manager)"]
        L1["Layer 1: Tactical Execution Engine<br/>(Single-Writer Queue, Sagas, Ack Loop, Jitter Solver)"]
    end

    LUA_EYE -->|"Log Stream"| WM
    LUA_HAND -->|"JAI_ACK"| L1
    L1 -->|"Ack Feedback / Reservations"| WM

    WM --> L0
    WM --> L2
    WM --> L3

    L2 -->|"Phase Goals, Budget Weights, Allowed Actions"| L3
    L0 -->|"P0/P1 Emergency Intents + DEFCON Signal"| ARB
    L3 -->|"P2/P3 Macro Intents & Sagas"| ARB
    L2 -->|"Phase Transition Intents (e.g. island_switch)"| ARB

    ARB -->|"Admitted Tasks"| L1
    L1 -->|"Atomic command.json (Single-In-Flight)"| LUA_HAND
```

### 1.1 Unified World Model (`ai/core/world_model.py`)
All 4 layers read from a single reconciled `WorldModel` rather than raw snapshots:
- **Multi-Stream State Fusion**: Merges `JAI_FAST`, `JAI_DELTA`, `JAI_MACRO`, and `JAI_MAP` into one coherent object with per-domain freshness timestamps (`last_fast_seq`, `last_macro_seq`).
- **In-Flight Reservation Ledger**: Tracks pending commitments before game state catches up:
  - `reserved_cash`: cash committed to sent/queued build, incubation, research, or expedition commands (released on Ack failure or next macro balance update).
  - `reserved_vehicles`: `(vehicle_type, target_id, expires_at)` to prevent double-dispatching Rangers/ACU before `is_under_repair` / `is_sedated` flips.
  - `reserved_hatchery_slots`: prevents over-queuing incubations into the same hatchery.
  - `blocked_cells`: `(grid_x, grid_z)` footprints that returned terrain/obstruction errors.
- **Derived Telemetry**: Exponential moving average (EMA) of `income_per_min`, power reserve margin, per-enclosure population/comfort risk, and `DEFCON` level (`GREEN`, `YELLOW`, `RED`).

### 1.2 Layer 0: Emergency Reflex (`EmergencyReflexFSM` v2)
- **Cadence**: Triggered on every `JAI_FAST` frame (1 Hz).
- **Authority**: Highest priority (`P0_EMERGENCY`, `P1_HIGH`). Deterministic rules only—zero search, zero heavy computation (<5ms).
- **Expanded Reflex Priority Stack**:
  1. **Storm Shelters (`P0`)**: `storm_warning == True` → `shelter_open_all`. When storm clears AND `escaped_carnivores == 0` AND `shelters_open == True` → `shelter_close_all` (removes reliance on volatile `_storm_opened_shelters` flag).
  2. **Escaped / Fence-Attacking Dinosaur (`P0`)**: `is_escaped` (not dead/sedated) → `acu_tranquilize`.
  3. **Sabotage / Power Outage (`P0`)**: Damaged power station or substation (`is_damaged` or `outage_building_ids`) → `ranger_repair` (prioritizing PowerStation > Substation > Fence > Guest Building).
  4. **Broken Fence Containment (`P1`)**: Fence segment damaged/broken → `ranger_repair` immediately before dinos wander out.
  5. **Sedated Escaped Dinosaur (`P1`)**: `is_sedated` and outside enclosure (or flagged escaped) → `acu_transport` back to home enclosure centroid (or sell if comfort unrecoverable).
  6. **Diseased Dinosaur (`P1`)**: `is_diseased` → `ranger_medicate`.
  7. **Dead Dinosaur Removal (`P1`)**: `is_dead` → `acu_transport` (prevents disease spread and rating penalty).
  8. **Low Feeder (`P2`)**: `feeder_reserves <= 0.25` → `ranger_resupply_feeder`.
- **Conflict Prevention (`DEFCON` Preemption)**:
  - `DEFCON_RED` (active storm, escaped carnivore, or >25% buildings unpowered): Asserts `freeze_capex = True` and `suspend_tactical_sagas = True`. Layer 2/3 may still evaluate, but the Arbiter drops/defers all `P2/P3` commands until `DEFCON` returns to `GREEN` for ≥10s.
  - `DEFCON_YELLOW` (disease outbreak, minor damage, escaped herbivore): Caps `P2/P3` command emission rate and preserves `EmergencyCashFloor`.

### 1.3 Layer 1: Tactical Execution Engine (`ai/tactical/executor.py`)
Layer 1 is the **only component allowed to write `runtime/command.json`**. It bridges high-level intents into reliable game actions:
- **Single-Writer Priority Queue**: Holds pending commands sorted by `(priority_rank, enqueue_time)`.
- **Strict In-Flight Protocol**: Sends at most one active `CommandBatch` at a time (up to `N=8` non-conflicting commands per batch). Waits for matching `CommandAck(batch_id)` or `ACK_TIMEOUT_SEC` (default `3.0s`).
  - *Preemption Exception*: If a `P0_EMERGENCY` command arrives while a `P2/P3` batch is in flight and unacked for >0.5s, Layer 1 immediately issues a new `batch_id` containing the `P0` command (the Lua side processes the new `batch_id`; any dropped `P2/P3` command is cleanly detected as unacked and re-queued).
- **Ack-Driven State Machine & Error Recovery**:

| Ack Status / `error_code` | Recovery Strategy | Cooldown / Backoff |
| :--- | :--- | :--- |
| `ok` | Mark step complete; update `WorldModel` reservation; advance Saga. | Vehicle target cooldown `25s` (cleared early if state resolves). |
| `rejected` (`NO_ACU_AVAILABLE` / `NO_RANGER_AVAILABLE`) | Re-queue with exponential backoff (vehicle fleet saturated). | `3s -> 6s -> 12s` (capped at `15s`, never blind `30s`). |
| `rejected` (`INSUFFICIENT_FUNDS`) | Abort/pause parent Saga; notify Layer 3 to re-evaluate budget. | Until `available_capex >= cost`. |
| `rejected` (`NO_HATCHERY_SPACE`) | Trigger `hatchery_release` if ready dino exists; else defer. | `10s`. |
| `rejected` (`TERRAIN_BLOCKED` / `OBSTRUCTED` / `SLOPE_TOO_STEEP`) | Run **Coordinate & Orientation Jitter Solver** (see below). | Immediate next tick (`0.5s`), max `12` attempts. |
| `expired` | Re-evaluate precondition against latest `WorldModel`; re-issue if still valid. | Immediate (`0.5s`). |
| `unsupported` (`*_CALIBRATION_PENDING` / `NO_*_API`) | Trip per-command **Circuit Breaker**; disable capability for session; log warning. | Permanent (until restart). |
| `TIMEOUT` (no Ack in `3.0s`) | Check if game is paused (`is_paused` or `fast_seq` frozen). If frozen, wait; else retry once with new `cmd_id` (idempotent commands only). | `3.0s`. |

- **Terrain-Blocked Coordinate & Orientation Jitter Solver**:
  When `build_place` or `fence_place` fails with terrain/obstruction rejection at `(x0, z0, rot0)`:
  1. Generate candidate perturbations in deterministic spiral order:
     - Radii $r \in \{4\text{m}, 8\text{m}, 14\text{m}, 22\text{m}\}$ × 8 angles $\theta_k = k \cdot 45^\circ$.
     - Orientation tweaks $\Delta\text{rot} \in \{0^\circ, +15^\circ, -15^\circ, +90^\circ, -90^\circ, 180^\circ\}$ at $r=0$ first, then at $r=4\text{m}, 8\text{m}$.
  2. Filter candidates against `WorldModel.blocked_cells` and minimum clearance to existing buildings/fences.
  3. Try up to `12` candidates. On success, record actual placed coordinates in `WorldModel` so dependent steps (e.g., connecting path/pylon) snap to the real position.
  4. If all `12` fail, mark the `(x0, z0)` sector as `blocked` in `WorldModel` and abort the Saga so Layer 3 / `IndustrialLayoutSolver` selects an alternate buildable sector.
- **Multi-Step Tactical Sagas (Dependency DAGs)**:
  Complex macro actions compile into resumable Sagas with explicit preconditions and state verification:
  - Example `BuildEnclosureSaga`:
    `1. Fence Perimeter (4+ segments)` → `2. Ranger Gate` → `3. Viewing Gallery + Path` → `4. Power Substation (if unpowered)` → `5. Hatchery + Feeder` → `6. Incubate Starter Batch` → `7. Release`.
  - Only **one CapEx Saga** executes at a time in early game (max 2 concurrent in late game) to avoid half-built enclosures draining cash.

### 1.4 Layer 2: Macro Campaign Phase Machine (`ai/macro/campaign_fsm.py`)
Layer 2 governs the island's lifecycle and sets **policy weights** and **allowed action sets** for Layer 3—it does not micromanage individual buildings.

```mermaid
stateDiagram-v2
    [*] --> BOOTSTRAP
    BOOTSTRAP --> POSITIVE_CASHFLOW: Core Ops + 1st Enclosure + >=3 Dinos + Cashflow > 0 (30s)
    POSITIVE_CASHFLOW --> FIVE_STAR_EXPANSION: Cash >= $1.2M & Income >= $35k/min & Star >= 2.0
    FIVE_STAR_EXPANSION --> ISLAND_UNLOCK_SWITCH: Star >= Target (3.0 or 5.0) & Unlock Met & DEFCON_GREEN (60s)
    FIVE_STAR_EXPANSION --> POSITIVE_CASHFLOW: Cash < $300k & Income < 0 (Austerity Fallback)
    ISLAND_UNLOCK_SWITCH --> BOOTSTRAP: island_id changed -> Reset Local WorldModel
```

| Campaign Phase | Primary Objective | Allowed CapEx Actions | Strategic Weight Profile (`w_phase`) |
| :--- | :--- | :--- | :--- |
| **`PHASE_0_BOOTSTRAP`** | Survive & establish minimal revenue loop without going bankrupt. | PowerStation, Ranger, ACU, 1st Herbivore Enclosure, Hatchery, Expedition/Fossil/Research Centers, Starter Herbivores (`Struthiomimus`, `Edmontosaurus`, `Triceratops`). | `Power=1.5, Safety=1.3, DinoRating=1.4, Facility=0.6, Research=0.5, Variety=0.7` |
| **`PHASE_1_POSITIVE_CASHFLOW`** | Stabilize income (`>$35k/min`), build 1st Guest Hub, unlock core genomes (≥50% viability) & key research (Power Output, Vaccines). | Guest Hub (Restaurant, ClothesShop, Arcade, Restroom, Shelter), Expeditions, Fossil Extraction/Sale, Essential Research, 2nd Enclosure. | `Power=1.3, Safety=1.2, DinoRating=1.2, Facility=1.2, Research=1.1, Variety=1.0` |
| **`PHASE_2_FIVE_STAR_EXPANSION`** | Systematically eliminate every sub-rating bottleneck to reach `5.0★` (Dino Rating, Variety, Welfare, Capacity/Hotels, Transport/Monorail, Coverage). | All enclosures (incl. high-ROI sauropods & compatible carnivores), Hotels, Monorail, Storm Defense, Advanced Genomes/Mods, Shop Tuning. | `Power=1.4, Safety=1.3, DinoRating=1.1, Facility=1.3, Research=0.9, Variety=1.2` |
| **`PHASE_3_ISLAND_UNLOCK_SWITCH`** | Safely transition to the next campaign island once unlock target (`3.0★` speedrun or `5.0★` completionist, configurable) is met. | Freeze new CapEx, finish active incubations, ensure `DEFCON_GREEN` for 60s, persist cross-island memory, issue `island_switch`. | `CapEx Frozen` |

- **Hysteresis**: All phase transitions require the guard condition to hold continuously for `30s` (or `60s` for `ISLAND_UNLOCK_SWITCH`) to prevent chatter.

### 1.5 Layer 3: Strategic Optimizer (`ai/macro/optimizer.py`)
- **Cadence**: Every `5.0s` (aligned with `JAI_MACRO` 0.2 Hz frames) when `DEFCON != RED` and Layer 1 queue has `< 3` pending macro tasks.
- **Role**: Diagnoses the single highest-leverage bottleneck, checks budget guardrails, selects the best `MacroAction` (or `Saga`), and submits it to the Priority Arbiter.
- **Coordination Guarantee**: Layer 3 never overrides Layer 0 (`DEFCON_RED` freeze), never bypasses Layer 1 (no direct file writes), and only picks actions permitted by Layer 2's active phase.

---

## 2. Closed-Loop Bottleneck Scoring & Arbitration Rules

### 2.1 Cash Guardrails & Austerity Mode
Before scoring any discretionary spend, the Arbiter computes spendable capital:
$$\text{EmergencyCashFloor} = \max\left(\$250{,}000,\; 1.5 \times \text{AvgStormRepairCost} + \text{PowerStationCost}\right)$$
$$\text{AvailableCapex} = \text{cash} - \text{EmergencyCashFloor} - \text{reserved\_inflight\_cash}$$

- **Hard Rule**: No `P2/P3` action may be admitted if $\text{Cost}(a) > \text{AvailableCapex}$ (exception: emergency PowerStation when park is in blackout and `cash >= PowerStationCost`).
- **Austerity Mode Trigger**: If `income_per_min < 0` and `cash < $500,000`:
  1. Pause all Expeditions and non-vaccine Research.
  2. Immediately liquidate all **valuable non-DNA minerals** (gold/platinum/amber sellables) in Fossil Center.
  3. Tune Guest Shop prices/staffing for positive margin, or incubate the single highest ROI-per-dollar unlocked herbivore (`Struthiomimus` / `Edmontosaurus`) to restore guest flow.

### 2.2 Dynamic Bottleneck Deficit Scores ($S_k \in [0, 100]$)
In JWE1, $\text{ParkStar} = 0.5 \cdot \text{DinoStar} + 0.5 \cdot \text{FacilityStar}$. Layer 3 computes 6 normalized deficit scores every 5s:

1. **Power Deficit (`S_power`)**:
   - Let $m = \frac{\text{total\_output} - \text{total\_usage}}{\max(1, \text{total\_output})}$.
   - If `len(outage_building_ids) > 0`: $S_{\text{power}} = 100$ (immediate hard priority: Substation/Pylon or PowerStation).
   - Else if $m < 0.10$: $S_{\text{power}} = 90$.
   - Else if $m < 0.20$: $S_{\text{power}} = 65 \cdot \frac{0.20 - m}{0.10}$.
   - Else: $S_{\text{power}} = 0$.
2. **Operations & Safety Deficit (`S_safety`)**:
   - Missing Ranger Station or ACU Center (after 1st enclosure): $S_{\text{safety}} = 95$.
   - Storm-prone islands (Muerta, Pena, Sorna) with `shelter_coverage < 0.85`: $S_{\text{safety}} = 85 \cdot (1 - \text{shelter\_coverage})$.
   - Storm Defense Station coverage on high-risk power stations `< 1.0` in Phase 2: $S_{\text{safety}} = 55$.
3. **Dinosaur Rating Deficit (`S_dino_rating`)**:
   - Let $R_{\text{target}}(\text{island})$ be the island's 5-star dinosaur rating target (e.g., Matanceros `1,500`, Muerta `2,500`, Tacaño `3,500`, Pena `4,000`, Sorna `5,000`).
   - $S_{\text{dino\_rating}} = 100 \cdot \text{clip}\left(\frac{R_{\text{target}} - R_{\text{current}}}{R_{\text{target}}},\; 0,\; 1\right)$.
   - *Welfare Modifier*: If `dino_welfare_rating < 0.90`, redirect spend from "incubate more" to "fix comfort/visibility/feeder" first!
4. **Species Variety & Genome Pipeline Deficit (`S_variety`)**:
   - Let $V_{\text{target}}(\text{island})$ be the variety threshold (e.g., `6` on Matanceros up to `12–15` on Sorna).
   - If `species_count < V_target`: $S_{\text{variety}} = 85 \cdot \frac{V_{\text{target}} - \text{species\_count}}{V_{\text{target}}}$.
   - If `viable_unlocked_species < V_target + 2`, this directly activates the **Expedition → Fossil Extraction** sub-pipeline.
5. **Facility & Guest Coverage Deficit (`S_facility`)**:
   - Evaluate sub-ratings $F = \{\text{food}, \text{drink}, \text{fun}, \text{shopping}, \text{restroom}, \text{shelter}, \text{transport}, \text{capacity}, \text{visibility}\}$, each in $[0, 1]$.
   - Identify $f^* = \arg\min_{f \in F} F[f]$.
   - $S_{\text{facility}} = 100 \cdot (1 - F[f^*])$.
   - **Action Mapping**:
     - `food/drink/fun/shopping` low & existing shop under-staffed or overpriced → **Zero-CapEx Shop Tune** first; if coverage radius gap → build `Restaurant` / `FastFood` / `ClothesShop` / `Arcade` near high-footfall Viewing Gallery.
     - `capacity` low (crowding penalty) → build `Hotel`.
     - `transport` low → build `Monorail` loop connecting Entrance ↔ Guest Hubs.
     - `visibility` low → add `ViewingGallery` / `ViewingPlatform` to uncovered enclosure.
6. **Research & Tech Opportunity (`S_research`)**:
   - Weighted sum of high-leverage unresearched tech prerequisites:
     - Tier 1 (`S=80`): Active disease cure (if undiagnosed disease present), `ImprovedOutput` (power), `DigYield` / `ExpeditionSpeed`.
     - Tier 2 (`S=55`): `StormDefense`, `HeavySteelElectricFence`, `IncubationSpeed`, `Hotel`, `Monorail`.
     - Tier 3 (`S=30`): Genome rating mods (`IntuitiveLearning`, `ReactionSpeed`, etc.) for late-game 5★ push.

### 2.3 Capital Allocation & Action Arbitration Formula
For each candidate `MacroAction` $a$ addressing bottleneck $k$ with estimated cost $C_a$, estimated star gain $\Delta\text{Star}_a$, and operational risk $R_a \in [0, 1]$ (e.g., high-comfort-threshold carnivores like `Velociraptor` or `IndominusRex` carry $R_a = 0.6$, stable herbivores carry $R_a = 0.05$):

$$\text{Priority}(a) = \frac{w_{\text{phase}}(k) \cdot S_k \cdot \left(1 + 10 \cdot \Delta\text{Star}_a\right)}{\max\left(0.5,\; \frac{C_a}{\$100\text{k}}\right)^{0.6} \cdot (1 + R_a)}$$

**Hard Arbitration Rules (Overrides)**:
1. **Blackout Override**: If `S_power >= 90`, Power expansion beats everything except Layer 0 emergencies.
2. **Zero-CapEx Before CapEx**: Free/cheap actions (`fossil_sell`, `fossil_extract`, `shop_configure`, `hatchery_release`, `contract_accept`) execute in parallel without consuming the CapEx Saga slot.
3. **Enclosure-Before-Incubation**: Never incubate a species unless an existing compatible enclosure (`planner.py:are_compatible` + `pop_max` + `min_area_m2` check) has capacity, OR a `BuildEnclosureSaga` has completed fences + gate + feeder.
4. **Expedition/Fossil Continuous Pipelining**: Whenever `AvailableCapex > $400k` and `expedition_teams_idle > 0` and (`S_variety > 20` or `fossil_storage < 80%`), keep expedition teams continuously dispatched to dig sites with the highest ROI uncompleted species (prioritizing `DigYield` sites for cash minerals in Phase 0/1 and high-ROI stable species in Phase 1/2).

### 2.4 Division Reputation & Anti-Sabotage Balancing
In JWE1, neglecting any of the 3 divisions (**Science**, **Entertainment**, **Security**) triggers catastrophic **Sabotage** (power station shutdowns, opened enclosure gates, poisoned dinosaurs).

- **Sabotage Risk Model**:
  Let $r_d \in [0, 1]$ be reputation for $d \in \{\text{science}, \text{entertainment}, \text{security}\}$, and $\Delta r = \max_d r_d - \min_d r_d$.
  - **Safe Band**: $\min_d r_d \ge 0.25$ AND $\Delta r \le 0.30$.
  - **Sabotage Warning**: $\min_d r_d < 0.25$ OR $\Delta r > 0.35$.
- **Contract Acceptance Heuristic**:
  When a contract offer arrives (or when requesting a contract from the lowest-reputation division):
  1. **Hazard Veto Filter (Always Reject)**:
     - Combat / kill contracts ("Have Species A kill Species B").
     - Uncontained carnivore contracts when no electric enclosure is ready.
     - Anti-safety contracts ("Keep shelters closed", "Sell key rating dino").
     - Contracts whose required spend exceeds `2 * AvailableCapex`.
  2. **Contract Score**:
     $$\text{ContractScore}(c) = 40 \cdot \left(1 - r_{\text{div}(c)}\right) + 30 \cdot \mathbb{I}[\text{div}(c) == \arg\min_d r_d] + 20 \cdot \text{PlanAlignment}(c) + 10 \cdot \min\left(1, \frac{\text{Reward}_c}{\$250\text{k}}\right)$$
     where $\text{PlanAlignment}(c) \in [0, 1]$ measures whether Layer 3 already wants to perform the contract's objective (e.g., reach power surplus, incubate an unlocked herbivore, complete research, reach facility rating).
  3. **Active Request Policy**: Whenever `active_contracts < max_slots`, proactively request a new contract from $\arg\min_d r_d$ (the lowest-reputation division) to keep all three bars advancing in lockstep.
  4. **Termination Guard**: Never terminate an active contract if $r_{\text{div}} < 0.35$ (termination inflicts a severe reputation drop that directly triggers sabotage). Only terminate if the contract is provably impossible AND $r_{\text{div}} \ge 0.45$.

---

## 3. Protocol v0.2 & IPC Scaling Analysis

### 3.1 Quantitative Scaling Limits of Protocol v0.1
When scaling from a Phase 1 test park (3 dinos, 0 buildings exported) to a 5-star park (**60–100 buildings**, **40–60 dinosaurs**, **128×128 terrain grid**):

| Data Domain | Per-Item JSON Size | Count (5★ Park) | Raw Payload Size | Current v0.1 Rate | Bandwidth / Risk |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Dinosaurs | ~280 B | 50 | ~14.0 KB | 1.0 Hz | High Lua GC churn |
| Buildings + Fences | ~210 B | 100 | ~21.0 KB | 1.0 Hz | Mostly static data resent every second |
| Park / Power / Campaign / Contracts / Research | ~3.5 KB | 1 | ~3.5 KB | 1.0 Hz | Slow-changing macro data |
| Buildable Grid Mask (128×128 raw JSON) | ~2 B/cell | 16,384 | ~32.8 KB | N/A | Impossible at 1 Hz |
| **Monolithic v0.1 Total** | — | — | **~38–71 KB / line** | **1.0 Hz** | **140–250 MB/hr log; C++ trace truncation!** |

**Four Failure Modes Identified**:
1. **C++ `api.debug.Trace` Line-Buffer Truncation**: Game engine trace loggers frequently cap single `Trace()` calls (typically 4 KB–16 KB). Once a monolithic snapshot exceeds that buffer, the JSON line is truncated mid-object, `json.loads()` fails silently in `LogStateWatcher`, and the Python brain goes **completely blind**.
2. **Lua Main-Thread Frame Stutter**: Pure-Lua recursive `_EncodeJson` over 150+ nested tables every 1.0s inside `Advance(nDeltaTime)` creates thousands of temporary strings and tables per second, causing noticeable simulation micro-stutters.
3. **Disk I/O Overhead**: `LogStateWatcher._mirror_snapshot()` re-writes `runtime/state.json` with `indent=2` on every tick, amplifying disk writes unnecessarily.
4. **Inbound `command.json` Race & Clock Skew**: Overwriting a single file faster than Lua's 0.5s poll drops commands, and comparing Python Unix epoch ms against Lua's monotonic performance timer breaks `ttl_ms`.

### 3.2 Protocol v0.2 Architecture: Rate-Split + Delta + Hard Line-Size Cap

Protocol v0.2 enforces a **strict `< 3,500 bytes` per `api.debug.Trace` line ceiling** (safe under even a 4 KB C++ trace buffer) by splitting telemetry into **4 rate-separated channels**:

| Channel Marker | Rate | Max Line Size | Payload Contents | Consumer Layer |
| :--- | :--- | :--- | :--- | :--- |
| `[JAI_FAST]` | **1.0 Hz** (or 2.0 Hz in `DEFCON_RED`) | `< 2.0 KB` | `seq`, `sim_time_sec`, `is_paused`, `island_id`, `cash`, `income_per_min`, `weather`, `shelters_open`, `power_summary` (`output`, `usage`, `outage_count`), `urgent_dinos[]` (ONLY dinos that are escaped/diseased/dead/sedated/comfort<threshold+0.1), `urgent_buildings[]` (ONLY damaged/unpowered/feeder≤0.30). | Layer 0 (Emergency) + WorldModel |
| `[JAI_DELTA]` | **0.5 Hz** (paginated, max `12` entities/line) | `< 3.5 KB` | Dirty-checked or round-robin slices of full `dinosaurs[]` and dynamic `buildings[]` (`page`, `total_pages`, `kind`: `"dinos"` \| `"buildings"`, `items[]`, `removed_ids[]`). Full sweep completes every 2–4s without ever spiking a single frame. | WorldModel + Layer 3 |
| `[JAI_MACRO]` | **0.2 Hz** (every `5.0s`) | `< 3.5 KB` | `ratings` (star, dino, facility, sub-ratings), `divisions` (`rep`, `active_contracts`, `pending_offers`), `hatcheries[]` (slots, species, progress), `expeditions`, `fossils`, `research`, `vehicles` (`acu_free/total`, `ranger_free/total`), `unlocked_species[]`, `unlocked_islands[]`. | Layer 2 + Layer 3 |
| `[JAI_MAP]` | **On-Demand / Island Load** (chunked) | `< 3.5 KB` | Static terrain/buildable grid chunks (`chunk_idx`, `chunk_total`, `origin`, `cell_size_m`, `rle_b64`), plus static fence/path graph on resync. | Layout Solver |
| `[JAI_ACK]` | **Event-Driven** (per batch) | `< 2.0 KB` | `batch_id`, `ref_fast_seq`, `processed_sim_time`, `results[]` (`cmd_id`, `status`, `error_code`, `entity_id`, `actual_pos`, `message`). | Layer 1 (`TacticalExecutor`) |

**Bandwidth Savings**: In a 50-dino, 100-building park, average log throughput drops from **~40–70 KB/s** (monolithic) to **~3–5 KB/s** (~11–18 MB/hr, a **~90% reduction**), with zero line-truncation risk and amortized Lua CPU cost (`< 0.5ms/frame`).

### 3.3 Inbound Command Channel v0.2 (Cobra-Safe Single-Path Protocol)
Because ACSE/Cobra Lua exposes `api.debug.ReadStringFromFile(path)` for a known file path (and does not guarantee directory-listing `lfs` APIs), Protocol v0.2 keeps the fixed `runtime/command.json` path but eliminates both the overwrite race and clock-skew bug:

1. **Python Single-Writer In-Flight Discipline**: `TacticalExecutor` never overwrites `command.json` while a batch is in flight unless preempted by a `P0_EMERGENCY` command; on preemption, it bundles the `P0` command with a new `batch_id` and automatically re-queues any unacked `P2/P3` commands.
2. **Lua Poll Cadence**: Increase `_PollCommands` cadence from `0.5s` to **`0.2s` (5 Hz)**—`ReadStringFromFile` + raw string equality check (`sRaw == self._sLastCmdRaw`) is negligible when idle and cuts emergency actuation latency by 2.5×.
3. **Sequence-Based TTL (Clock-Skew Immune)**: Replace wall-clock `issued_at_ms + ttl_ms` validation in Lua with:
   ```json
   {
     "schema_version": "0.2.0",
     "kind": "command_batch",
     "batch_id": "b-000412-a9f3",
     "ref_fast_seq": 1240,
     "max_seq_lag": 5,
     "commands": [
       {
         "cmd_id": "c-01",
         "type": "build_place",
         "priority": "normal",
         "params": { "building_type": "PowerStation", "position": {"x": 120.0, "y": 0.0, "z": -45.0}, "rotation_deg": 90.0 }
       }
     ]
   }
   ```
   In Lua: if `self._nFastSeq - batch.ref_fast_seq > batch.max_seq_lag`, Lua rejects the batch with `status = "expired"` and emits `[JAI_ACK]`. This works identically across pauses, loading screens, and arbitrary host/engine clock offsets.
4. **Expanded v0.2 Command Vocabulary** (subject to Track 1–3 Lua API verification):
   - *Existing (v0.1)*: `ping`, `shelter_open_all`, `shelter_close_all`, `acu_tranquilize`, `acu_transport`, `ranger_medicate`, `ranger_repair`, `ranger_resupply_feeder`, `hatchery_incubate`, `hatchery_release`, `build_place`, `fence_place`.
   - *New (v0.2)*: `path_place`, `power_pylon_place`, `demolish`, `expedition_dispatch`, `fossil_extract`, `fossil_sell`, `research_start`, `contract_accept`, `contract_request`, `contract_terminate`, `shop_configure`, `dino_sell`, `island_switch`, `request_resync`.
5. **Ack Enrichment**: `CommandResult` adds optional `entity_id` (newly created building/dino ID) and `actual_pos` (`Vec3`), enabling closed-loop WorldModel binding without guessing which entity was just placed.

---

## 4. Concrete Implementation Roadmap (Phase 4 / Phase 5 / Phase 6)

### Phase 4: Closed-Loop Control, Protocol v0.2 & Tactical Reliability
*Goal: Upgrade the plumbing and reflex brain from open-loop copilot to a rock-solid, Ack-verified, scale-safe control loop.*

| Order | Engineering Deliverable | Key Files |
| :--- | :--- | :--- |
| **4.1** | Define Protocol v0.2 schemas & Pydantic v2 models (`FastFrame`, `DeltaFrame`, `MacroFrame`, `MapChunk`, `CommandBatchV2`, `CommandAckV2`). | `protocol/v0.2/*.schema.json`, `ai/bridge/models.py` |
| **4.2** | Refactor `JurassicAIBridge.lua` to rate-split channels (`[JAI_FAST]` 1Hz, `[JAI_DELTA]` 0.5Hz paginated, `[JAI_MACRO]` 0.2Hz), 0.2s command polling, `<3.5KB` line guard, and `ref_fast_seq` TTL check. | `mod/src/Managers/JurassicAIBridge.lua` |
| **4.3** | Upgrade `LogStateWatcher` to parse all v0.2 markers, throttle `runtime/state.json` mirror writes (1 per 5s), and feed `WorldModel` (Digital Twin + reservation ledger). | `ai/bridge/watcher.py`, `ai/core/world_model.py` |
| **4.4** | Build **Layer 1 `TacticalExecutor`** (single-writer priority queue, Ack state machine, exponential backoff on busy vehicles, Circuit Breaker, Coordinate Jitter Solver). | `ai/tactical/executor.py`, `ai/tactical/jitter.py` |
| **4.5** | Upgrade **Layer 0 `EmergencyReflexFSM` v2** (Ack-aware cooldowns, `DEFCON` state, sedated-dino transport, dead-dino cleanup, power outage priority, restart-safe shelter state). | `ai/emergency/fsm.py` |

**Phase 4 Verification Milestones**:
- **M4.1 (Unit & Fuzz Suite)**: 100% pass on offline mock tests for packet truncation guard (`max_line_bytes <= 3500`), `P0` preemption over `P3` without command loss, `ref_fast_seq` expiry, and 12-step jitter spiral convergence.
- **M4.2 (Live Soak Test)**: 30-minute live JWE1 run with 20+ dinos and induced storm + escaped dino + busy-vehicle stress: `< 1.0s` emergency dispatch latency, `0` dropped/corrupted JSON frames, `0` silent command overwrites.

---

### Phase 5: Single-Island Autonomous 5-Star Engine (Isla Matanceros → Muerta)
*Goal: Achieve unattended 0→5★ autonomous operation on a single island by wiring Track 1–3 verified build/campaign APIs into Layers 1–3.*

| Order | Engineering Deliverable | Key Files |
| :--- | :--- | :--- |
| **5.1** | Integrate Track 1–3 verified Lua APIs for building/fence/path placement, ratings/power telemetry, and Expedition/Fossil/Research/Contract calls into `JurassicAIBridge.lua`. | `mod/src/Managers/JurassicAIBridge.lua` |
| **5.2** | Implement **Tactical Sagas** (`BuildEnclosureSaga`, `ExpandPowerSaga`, `BuildGuestHubSaga`, `IncubateAndReleaseSaga`) with step-by-step WorldModel verification. | `ai/tactical/sagas.py` |
| **5.3** | Upgrade `IndustrialLayoutSolver` v2 to consume `JAI_MAP` buildable masks + existing building footprints + `blocked_cells` instead of assuming flat origin `(0, 0)`. | `ai/layout/solver.py` |
| **5.4** | Implement **Layer 3 `StrategicOptimizer`** (6-pillar bottleneck scoring, `AvailableCapex` + `EmergencyCashFloor` guardrails, Austerity Mode, dynamic `planner.py` delta planning). | `ai/macro/optimizer.py`, `ai/optimizer/planner.py` |
| **5.5** | Implement **Division Anti-Sabotage & Contract Manager** + **Shop Price/Staff Auto-Tuner** + **Continuous Expedition/Fossil/Research Pipeline**. | `ai/macro/contracts.py`, `ai/macro/economy.py` |

**Phase 5 Verification Milestones**:
- **M5.1 (Offline Simulation Replay)**: Deterministic simulator verifies bottleneck scoring converges from `0★` to `5★` without bankruptcy or division imbalance (`max(rep) - min(rep) <= 0.30`).
- **M5.2 (Live Autonomous Matanceros Run)**: Unattended run on Isla Matanceros from fresh start (or early save) reaches **`5.0★`** with:
  - `0` division sabotage events,
  - `>= 95%` placement Saga completion rate (with jitter recovery),
  - `0` unrecovered dinosaur escapes or bankruptcies.

---

### Phase 6: Full-Campaign Multi-Island Autonomy & Hardening (Matanceros → Sorna)
*Goal: Unattended multi-island campaign progression across all 5 Muertes islands with crash recovery and observability.*

| Order | Engineering Deliverable | Key Files |
| :--- | :--- | :--- |
| **6.1** | Implement **Layer 2 `CampaignPhaseFSM`** (`BOOTSTRAP -> POSITIVE_CASHFLOW -> FIVE_STAR_EXPANSION -> ISLAND_UNLOCK_SWITCH`) with cross-island persistent state (unlocked genomes/research) and local reset on `island_id` change. | `ai/macro/campaign_fsm.py` |
| **6.2** | Add **Island Risk Profiles** (`Matanceros`, `Muerta`, `Tacaño`, `Pena`, `Sorna`) tuning `EmergencyCashFloor`, storm defense priority, enclosure footprint sizing (tight maps like Isla Pena), and variety/rating targets. | `ai/macro/island_profiles.py` |
| **6.3** | Add **Crash Recovery & Checkpointing** (`runtime/brain_state.json`) so restarting Python mid-run cleanly reconstructs active Sagas, `blocked_cells`, and campaign phase via `request_resync`. | `ai/core/persistence.py` |
| **6.4** | Build **Structured Decision Telemetry & Replay Harness** (logs every bottleneck score vector, chosen action, and Ack outcome to JSONL for post-mortem debugging and regression testing). | `ai/telemetry/recorder.py`, `tests/replay/` |

**Phase 6 Verification Milestones**:
- **M6.1 (Restart Resilience)**: Killing and restarting the Python process mid-storm and mid-`BuildEnclosureSaga` recovers within `5s` with zero duplicate builds or orphaned vehicles.
- **M6.2 (Multi-Island Campaign Run)**: Unattended progression from Isla Matanceros → Isla Muerta (handling Muerta's starting debt + frequent storms) → Isla Tacaño, unlocking islands automatically and sustaining `>= 4.5★`–`5.0★` per island.
