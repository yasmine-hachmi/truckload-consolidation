#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Created on Wed Nov 11 09:06:34 2026

@author: isaaccheung
"""

import sys
import time
import pandas as pd
import gurobipy as gp
from gurobipy import GRB

SHOW_GUROBI_LOG = False          # set True to see the full Gurobi log
TIME_LIMIT = 900                 # seconds allowed for Gurobi (None = no limit)
SELF_CHECK = True                # re-check every generated tour with simulate()
PRINT_TOURS = False              # True prints every selected tour (the CSV files always contain them)

# ----------------------------------------------------------------------
# 1. Read data
# ----------------------------------------------------------------------
# Edit DEFAULT_PATH. From a terminal you can also pass an .xlsx path as an argument
# (only arguments ending in .xlsx are used, so Jupyter/Spyder arguments are ignored).
DEFAULT_PATH = "data/project1_main.xlsx"
path = next((a for a in sys.argv[1:] if a.endswith(".xlsx")), DEFAULT_PATH)
data = pd.read_excel(path, sheet_name=None)

shipments = data["shipments"].set_index("shipment_id")
facilities = data["facilities"].set_index("facility_id")
depots = data["depots"].set_index("depot_id")
tractors = data["tractors"]
equipment = data["equipment"].set_index("equipment_id")
tl_costs = data["tl_costs"].set_index("equipment_id")
driver_rules = data["driver_rules"].set_index("parameter")["value"]
params = data["parameters"].set_index("parameter")["value"]
ltl_rates = data["ltl_rates"]
dist = data["distance_matrix"]

# Sets
I = list(shipments.index)                                   # shipment IDs
D = list(range(1, int(params["demand_days"]) + 1))          # days 1,...,7 (3 in the simplified file)

# Time data are multiples of 0.25 h, so the program works in whole quarter-hours (no rounding errors)
def q(hours):
    v = float(hours) * 4
    assert v.is_integer(), f"{hours} h is not a multiple of 0.25 h"
    return int(round(v))

MAX_DRIVE = q(driver_rules["max_drive_hours"])              # C11   (11 h -> 44)
MAX_DUTY = q(driver_rules["max_duty_hours"])                # C13   (14 h -> 56)
BREAK_AFTER = q(driver_rules["break_after_drive_hours"])    # C12   (8 h -> 32)
BREAK_LEN = q(driver_rules["break_hours"])                  # 0.5 h -> 2
MAX_STOPS = int(params["max_stops"])                        # C04   service events per tour (8 -> 4 shipments)
MAX_SHIP = MAX_STOPS // 2
LIFO = int(params["lifo_required"]) == 1                    # C16

# ----------------------------------------------------------------------
# 1b. Validate the data and the assumptions of this program
# ----------------------------------------------------------------------
def validate_data():
    # Data checks (README section 6)
    assert shipments.index.is_unique, "duplicate shipment_id"
    assert (set(shipments["origin_id"]) | set(shipments["destination_id"])) <= set(facilities.index), "unknown facility in shipments"
    assert set(tractors["home_depot_id"]) <= set(depots.index), "unknown depot in tractors"
    assert set(tractors["equipment_id"]) <= set(equipment.index) & set(tl_costs.index), "tractor equipment missing in equipment / tl_costs"
    assert (shipments[["weight_lb", "linear_feet", "pallets"]] > 0).all().all(), "weight, length and pallets must be positive"
    assert (shipments["pickup_open_hour"] < shipments["pickup_close_hour"]).all(), "pickup window out of order"
    assert (shipments["delivery_open_hour"] < shipments["delivery_close_hour"]).all(), "delivery window out of order"
    assert not dist.duplicated(["from_id", "to_id"]).any(), "duplicate directed pair in distance_matrix"
    places = list(facilities.index) + list(depots.index)
    have = set(zip(dist["from_id"], dist["to_id"]))
    missing = [(a, b) for a in places for b in places if a != b and (a, b) not in have]
    assert not missing, f"distance_matrix is missing {missing[:3]}"
    assert set(shipments["temperature"]) <= {"ambient", "chilled"}, "unknown temperature value"
    # Time data must be multiples of 0.25 h (q() checks each value)
    for col in ["pickup_open_hour", "pickup_close_hour", "delivery_open_hour", "delivery_close_hour",
                "pickup_service_hours", "delivery_service_hours"]:
        shipments[col].map(q)
    for col in ["open_hour", "close_hour"]:
        facilities[col].map(q); depots[col].map(q)
    for col in ["shift_start_hour", "shift_end_hour"]:
        tractors[col].map(q)
    dist["drive_hours"].map(q)
    # Assumptions behind the break rule (C12): a break at a stop is always enough, and shifts give the minimum rest
    assert dist["drive_hours"].max() <= driver_rules["break_after_drive_hours"], \
        "a single leg is longer than the break threshold: a break would be needed in the middle of a leg"
    shift_len = tractors["shift_end_hour"] - tractors["shift_start_hour"]
    assert (shift_len <= 24 - driver_rules["min_rest_hours"]).all(), "a shift leaves less than min_rest_hours of rest"
    assert (tractors["shift_end_hour"] <= 24).all(), "a shift ends after midnight"
    assert params["lifo_required"] in (0, 1), "lifo_required must be 0 or 1"

validate_data()

# ----------------------------------------------------------------------
# 1c. Index the data (integers are faster than strings inside the search)
# ----------------------------------------------------------------------
places = list(facilities.index) + list(depots.index)
LOC = {p: k for k, p in enumerate(places)}
NP = len(places)
INF = 10 ** 9
DQ = [[0] * NP for _ in range(NP)]                          # driving time in quarter-hours
MI = [[0.0] * NP for _ in range(NP)]                        # miles
for a, b, m, t in zip(dist["from_id"], dist["to_id"], dist["distance_miles"], dist["drive_hours"]):
    DQ[LOC[a]][LOC[b]] = q(t)
    MI[LOC[a]][LOC[b]] = float(m)

# Lower bound on the driving time between two places going through any stops (shortest path).
# The matrix does not obey the triangle inequality exactly, so this is used only for pruning, never as a leg time.
LB = [row[:] for row in DQ]
for k in range(NP):
    for a in range(NP):
        for b in range(NP):
            if LB[a][k] + LB[k][b] < LB[a][b]:
                LB[a][b] = LB[a][k] + LB[k][b]

NS = len(I)
IDX = {i: n for n, i in enumerate(I)}
DAYOF = [int(shipments.loc[i, "day"]) for i in I]
WGT = [float(shipments.loc[i, "weight_lb"]) for i in I]
LEN = [float(shipments.loc[i, "linear_feet"]) for i in I]
PAL = [float(shipments.loc[i, "pallets"]) for i in I]
CHILLED = [shipments.loc[i, "temperature"] == "chilled" for i in I]
_classes = {}
CLS = [_classes.setdefault((shipments.loc[i, "temperature"], shipments.loc[i, "compatibility_group"]), len(_classes)) for i in I]

def event_window(j, kind):
    """Location index, earliest start, latest finish and handling time of a pickup (0) or delivery (1).
    The window is the intersection of the shipment window and the facility hours (C07)."""
    row = shipments.loc[I[j]]
    if kind == 0:
        loc, lo, hi, dur = row["origin_id"], row["pickup_open_hour"], row["pickup_close_hour"], row["pickup_service_hours"]
    else:
        loc, lo, hi, dur = row["destination_id"], row["delivery_open_hour"], row["delivery_close_hour"], row["delivery_service_hours"]
    return (LOC[loc], max(q(lo), q(facilities.loc[loc, "open_hour"])),
            min(q(hi), q(facilities.loc[loc, "close_hour"])), q(dur))

PL, PLO, PHI, PD, QL, QLO, QHI, QD = ([] for _ in range(8))
for j in range(NS):
    l, lo, hi, d = event_window(j, 0); PL.append(l); PLO.append(lo); PHI.append(hi); PD.append(d)
    l, lo, hi, d = event_window(j, 1); QL.append(l); QLO.append(lo); QHI.append(hi); QD.append(d)
QLATE = [QHI[j] - QD[j] for j in range(NS)]                  # latest start of a delivery
DAY_SHIPS = {d: [j for j in range(NS) if DAYOF[j] == d] for d in D}

# Tractor types: same depot, equipment and shift  ->  interchangeable (C02 is then "at most n tours of that type per day")
TT = []
for (h, e, s0, s1), grp in tractors.groupby(["home_depot_id", "equipment_id", "shift_start_hour", "shift_end_hour"]):
    TT.append({
        "depot": h, "depot_idx": LOC[h], "equip": e,
        "capW": float(equipment.loc[e, "weight_capacity_lb"]), "capL": float(equipment.loc[e, "length_capacity_feet"]),
        "capP": float(equipment.loc[e, "pallet_capacity"]), "chilled": int(equipment.loc[e, "chilled_capable"]) == 1,
        "rate": float(tl_costs.loc[e, "linehaul_cad_per_mile"]), "minc": float(tl_costs.loc[e, "minimum_linehaul_cad"]),
        "extra": float(tl_costs.loc[e, "extra_stop_cad"]),
        "start": max(q(depots.loc[h, "open_hour"]), q(s0)),            # C10 depot hours and shift: take the intersection
        "end": min(q(depots.loc[h, "close_hour"]), q(s1)),
        "n": len(grp), "ids": sorted(grp["tractor_id"]),
        "drivers": dict(zip(grp["tractor_id"], grp["driver_name"])),
    })

def tour_cost(tt, miles, n_ship):
    """TL cost: max(minimum, rate x miles) + extra-stop fee for every event after the first two (2n - 2)."""
    return max(tt["minc"], tt["rate"] * miles) + tt["extra"] * (2 * n_ship - 2)

# ----------------------------------------------------------------------
# 2. LTL cost: L(i) = base cost x (1 + fuel surcharge); lower bounds inclusive, upper exclusive
# ----------------------------------------------------------------------
def ltl_cost(i):
    row = shipments.loc[i]
    d = MI[LOC[row["origin_id"]]][LOC[row["destination_id"]]]   # direct origin-destination distance
    match = ltl_rates[(ltl_rates["freight_class"] == row["freight_class"])
                      & (ltl_rates["weight_from_lb"] <= row["weight_lb"]) & (row["weight_lb"] < ltl_rates["weight_to_lb"])
                      & (ltl_rates["distance_from_miles"] <= d) & (d < ltl_rates["distance_to_miles"])]
    assert len(match) == 1, f"LTL rate match error for {i}"      # no match or several matches is an input error
    return float(match.iloc[0]["base_cost_cad"] * (1 + match.iloc[0]["fuel_surcharge_pct"]))

L = {i: ltl_cost(i) for i in I}
LJ = [L[i] for i in I]

# ----------------------------------------------------------------------
# 3. Reference check of ONE tour (all rules C04-C16), step by step
# ----------------------------------------------------------------------
def simulate(tt, seq):
    """seq = ordered events (shipment index j, kind) with kind 0 = pickup, 1 = delivery.
    Every stop starts as early as possible; a 0.5 h break is inserted after service at a stop when the next leg
    would take the driving since the last break above 8 h (C12). Returns the tour data, or None if infeasible."""
    n = len(seq) // 2
    if n == 0 or len(seq) != 2 * n or len(seq) > MAX_STOPS:                      # C04
        return None
    ships = [j for j, k in seq if k == 0]
    if len(set(ships)) != n or sorted(ships) != sorted(j for j, k in seq if k == 1):
        return None
    if len({DAYOF[j] for j in ships}) != 1:                                      # C04 same day
        return None
    depot = tt["depot_idx"]
    t, loc, psi, drive, miles = tt["start"], depot, 0, 0, 0.0
    lw = ll = lp = 0.0
    onboard, picked, cls = [], set(), None
    events, depart = [], None
    for j, k in seq:
        if k == 0:                                                               # pickup
            if j in picked or (onboard and CLS[j] != cls):                       # C14 same temperature and group on board
                return None
            if CHILLED[j] and not tt["chilled"]:                                 # C15 chilled freight needs a REEFER
                return None
            nloc, lo, hi, dur = PL[j], PLO[j], PHI[j], PD[j]
        else:                                                                    # delivery
            if j not in onboard or (LIFO and onboard[-1] != j):                  # C05 / C16
                return None
            nloc, lo, hi, dur = QL[j], QLO[j], QHI[j], QD[j]
        tau = DQ[loc][nloc]
        if psi + tau > BREAK_AFTER:                                              # C12 break at the stop we are leaving
            if not events:
                return None
            events.append({"shipment": "", "kind": "BREAK", "location": places[loc], "arrive": t, "start": t, "end": t + BREAK_LEN,
                           "load_lb": lw, "load_ft": ll, "load_pallets": lp})
            t += BREAK_LEN
            psi = 0
        arrive = t + tau                                                         # C08 time propagation
        start = max(arrive, lo)                                                  # arriving early: wait for the window
        if start + dur > hi:                                                     # C07
            return None
        if depart is None:
            depart = start - tau                                                 # leave later to avoid idling at the first stop
            arrive = start
        drive += tau
        psi += tau
        miles += MI[loc][nloc]
        sign = 1 if k == 0 else -1
        lw += sign * WGT[j]; ll += sign * LEN[j]; lp += sign * PAL[j]
        if lw > tt["capW"] or ll > tt["capL"] or lp > tt["capP"]:    # C06 three capacities
            return None
        if k == 0:
            picked.add(j); onboard.append(j); cls = CLS[j]
        else:
            onboard.remove(j)
            if not onboard:
                cls = None
        events.append({"shipment": I[j], "kind": "P" if k == 0 else "Q", "location": places[nloc], "arrive": arrive, "start": start,
                       "end": start + dur, "load_lb": lw, "load_ft": ll, "load_pallets": lp})
        t, loc = start + dur, nloc
    if onboard:
        return None
    tau = DQ[loc][depot]                                                         # C09 return to the home depot
    if psi + tau > BREAK_AFTER:
        events.append({"shipment": "", "kind": "BREAK", "location": places[loc], "arrive": t, "start": t, "end": t + BREAK_LEN,
                       "load_lb": 0.0, "load_ft": 0.0, "load_pallets": 0.0})
        t += BREAK_LEN
    back = t + tau
    drive += tau
    miles += MI[loc][depot]
    if drive > MAX_DRIVE:                                                        # C11
        return None
    if back > tt["end"] or depart < tt["start"]:                                 # C10
        return None
    if back - depart > MAX_DUTY:                                                 # C13
        return None
    return {"miles": miles, "drive": drive / 4, "depart": depart / 4, "back": back / 4, "duty": (back - depart) / 4,
            "cost": tour_cost(tt, miles, n), "events": events}

# ----------------------------------------------------------------------
# 4. Build the feasible tours (depth-first search with pruning)
# ----------------------------------------------------------------------
def search_tours(d, ti, tt, found):
    """All feasible tours of one tractor type on day d. A tour is built event by event; a partial tour is dropped as soon
    as a window, capacity, compatibility, LIFO, driving or depot-hour limit can no longer be met. For every
    (day, type, set of shipments) only the cheapest order is kept, and a tour that costs at least as much as sending the same
    shipments by LTL is dropped (it can never help)."""
    depot, START, END = tt["depot_idx"], tt["start"], tt["end"]
    capW, capL, capP = tt["capW"], tt["capL"], tt["capP"]
    ids = [j for j in DAY_SHIPS[d] if tt["chilled"] or not CHILLED[j]]          # C15
    LBd = [LB[a][depot] for a in range(NP)]                                      # lower bound of the way home

    def rec(t, loc, psi, drive, miles, lw, ll, lp, onboard, ships, cls, seq, dep0):
        row = DQ[loc]
        # ---- next event = a pickup
        if len(ships) < MAX_SHIP:                                                # C04
            for j in ids:
                if j in ships or (onboard and CLS[j] != cls):                    # C14
                    continue
                nw, nl, npal = lw + WGT[j], ll + LEN[j], lp + PAL[j]
                if nw > capW or nl > capL or npal > capP:                        # C06
                    continue
                nloc = PL[j]
                tau = row[nloc]
                t1, psi1 = t, psi
                if psi + tau > BREAK_AFTER:                                      # C12
                    t1, psi1 = t + BREAK_LEN, 0
                arrive = t1 + tau
                start = arrive if arrive > PLO[j] else PLO[j]
                end = start + PD[j]
                if end > PHI[j]:                                                 # C07
                    continue
                drive1 = drive + tau
                if drive1 + LBd[nloc] > MAX_DRIVE or end + LBd[nloc] > END:      # C11, C10 (lower bounds)
                    continue
                lrow = LB[nloc]
                if end + lrow[QL[j]] > QLATE[j]:
                    continue
                if any(end + lrow[QL[k]] > QLATE[k] for k in onboard):
                    continue
                rec(end, nloc, psi1 + tau, drive1, miles + MI[loc][nloc], nw, nl, npal,
                    onboard + (j,), ships + (j,), CLS[j], seq + (2 * j,), dep0 if seq else start - tau)
        # ---- next event = a delivery (LIFO: only the last loaded shipment)
        for k in ((onboard[-1],) if LIFO else onboard) if onboard else ():
            nloc = QL[k]
            tau = row[nloc]
            t1, psi1 = t, psi
            if psi + tau > BREAK_AFTER:                                          # C12
                t1, psi1 = t + BREAK_LEN, 0
            arrive = t1 + tau
            start = arrive if arrive > QLO[k] else QLO[k]
            end = start + QD[k]
            if end > QHI[k]:                                                     # C07
                continue
            drive1 = drive + tau
            if drive1 + LBd[nloc] > MAX_DRIVE or end + LBd[nloc] > END:
                continue
            rest = tuple(x for x in onboard if x != k)
            lrow = LB[nloc]
            if any(end + lrow[QL[x]] > QLATE[x] for x in rest):
                continue
            nseq = seq + (2 * k + 1,)
            psi2 = psi1 + tau
            miles1 = miles + MI[loc][nloc]
            nw, nl, npal = lw - WGT[k], ll - LEN[k], lp - PAL[k]
            if not rest:                                                         # truck is empty: the tour can end here
                taur = DQ[nloc][depot]
                end2 = end + BREAK_LEN if psi2 + taur > BREAK_AFTER else end     # C12 break before driving home
                back = end2 + taur
                if back <= END and drive1 + taur <= MAX_DRIVE and back - dep0 <= MAX_DUTY:    # C09, C10, C11, C13
                    key = (d, ti, tuple(sorted(j for j in ships)))
                    cost = tour_cost(tt, miles1 + MI[nloc][depot], len(ships))
                    if cost < sum(LJ[j] for j in ships):
                        if key not in found or cost < found[key][0]:
                            found[key] = (cost, nseq, miles1 + MI[nloc][depot])
                if len(ships) >= MAX_SHIP:
                    continue
                rec(end, nloc, psi2, drive1, miles1, 0.0, 0.0, 0.0, (), ships, None, nseq, dep0)
            else:
                rec(end, nloc, psi2, drive1, miles1, nw, nl, npal, rest, ships, cls, nseq, dep0)

    rec(START, depot, 0, 0, 0.0, 0.0, 0.0, 0.0, (), (), None, (), None)

def generate_tours(days=None):
    found = {}
    for d in (days or D):
        t0 = time.time()
        before = len(found)
        for ti, tt in enumerate(TT):
            search_tours(d, ti, tt, found)
        print(f"  day {d}: {len(found) - before} tours ({time.time() - t0:.0f}s)", flush=True)
    tours = []
    for (d, ti, ships), (cost, seq, miles) in sorted(found.items()):
        tours.append({"day": d, "type": ti, "ships": ships, "cost": cost, "seq": [(c // 2, c % 2) for c in seq], "miles": miles})
    if SELF_CHECK:                                   # every tour must also pass the reference check, with the same cost
        for tr in tours:
            res = simulate(TT[tr["type"]], tr["seq"])
            assert res is not None and abs(res["cost"] - tr["cost"]) < 1e-6, f"self-check failed for {tr}"
    return tours

def savings_heuristic(tours):
    """Rank profitable pairs by savings, then do the same for single shipments.
    Use the cheapest feasible schedule for each day and vehicle group.
    Break ties by day, shipment IDs, and vehicle group.
    """
    remaining = set(I)
    capacity = {idx: tt["n"] for idx, tt in enumerate(TT)}
    used = {}
    selected = []
    candidates = []

    for tour in tours:
        if len(tour["ships"]) > 2:
            continue
        shipment_ids = tuple(sorted(I[j] for j in tour["ships"]))
        saving = sum(L[i] for i in shipment_ids) - tour["cost"]
        if saving > 0:
            group = tour["type"]
            rank = (-len(shipment_ids), -saving, tour["day"], shipment_ids, group)
            candidates.append((rank, tour, shipment_ids, group))

    for _, tour, shipment_ids, group in sorted(candidates, key=lambda item: item[0]):
        key = (tour["day"], group)
        booked = used.get(key, 0)
        if booked < capacity[group] and remaining.issuperset(shipment_ids):
            used[key] = booked + 1
            remaining.difference_update(shipment_ids)
            selected.append(tour)

    ltl = [i for i in I if i in remaining]
    cost = sum(tour["cost"] for tour in selected) + sum(L[i] for i in ltl)
    return selected, ltl, cost


# ----------------------------------------------------------------------
# 5. Gurobi model
# ----------------------------------------------------------------------
def solve(tours):
    R = range(len(tours))

    model = gp.Model("Consolidation")
    model.Params.MIPGap = 0                 # Gurobi's default tolerates a 0.01% gap; 0 asks for a proven optimum
    model.Params.OutputFlag = 1 if SHOW_GUROBI_LOG else 0
    if TIME_LIMIT:
        model.Params.TimeLimit = TIME_LIMIT

    # Decision variables (binary, C03)
    x = model.addVars(len(tours), vtype=GRB.BINARY, name="x")      # x[r]: tour r selected
    y = model.addVars(I, vtype=GRB.BINARY, name="y")               # y[i]: shipment i on LTL

    # Objective: truckload tour costs + LTL costs
    model.setObjective(
        gp.quicksum(tours[r]["cost"] * x[r] for r in R) + gp.quicksum(L[i] * y[i] for i in I),
        GRB.MINIMIZE)

    # C01: every shipment is served exactly once
    tours_with = {i: [] for i in I}
    for r in R:
        for j in tours[r]["ships"]:
            tours_with[I[j]].append(r)
    model.addConstrs((y[i] + gp.quicksum(x[r] for r in tours_with[i]) == 1 for i in I), name="C01")

    # C02: one tour per tractor per day -> at most (#tractors of the type) tours of each tractor type per day
    tours_in = {(d, ti): [] for d in D for ti in range(len(TT))}
    for r in R:
        tours_in[tours[r]["day"], tours[r]["type"]].append(r)
    model.addConstrs((gp.quicksum(x[r] for r in tours_in[d, ti]) <= TT[ti]["n"] for d in D for ti in range(len(TT))), name="C02")

    t0 = time.time()
    model.optimize()
    runtime = time.time() - t0
    return model, x, y, runtime

# ----------------------------------------------------------------------
# 6. Main: build tours -> solve -> report
# ----------------------------------------------------------------------
if __name__ == "__main__":
    t_start = time.time()
    print(f"Building feasible tours for {len(I)} shipments, {len(D)} days, {len(TT)} tractor types ...", flush=True)
    tours = generate_tours()
    print(f"Feasible tours kept: {len(tours)} ({time.time() - t_start:.0f}s). Solving ...", flush=True)

    try:
        model, x, y, runtime = solve(tours)
    except gp.GurobiError as err:
        raise SystemExit(f"Gurobi error: {err}\nIf it says the model is too large, your Gurobi license is size-limited: "
                         "use an academic / full license (the model has about "
                         f"{len(tours) + len(I)} variables).")

    heuristic_start = time.perf_counter()
    heuristic_tours, heuristic_ltl, heuristic_cost = savings_heuristic(tours)
    heuristic_runtime = time.perf_counter() - heuristic_start
    baseline_cost = sum(L.values())
    heuristic_saving = baseline_cost - heuristic_cost
    heuristic_pct = heuristic_saving / baseline_cost if baseline_cost else 0
    print(f"Savings heuristic cost: CAD {heuristic_cost:,.2f}")
    print(f"Heuristic savings vs all-LTL: CAD {heuristic_saving:,.2f} ({heuristic_pct:.2%})")
    print(f"Heuristic plan: {len(heuristic_tours)} TL tours, {len(heuristic_ltl)} LTL shipments "
          f"({heuristic_runtime:.3f}s after route generation)")
    print(f"Gurobi settings: MIPGap = 0, TimeLimit = {TIME_LIMIT} s")
    if model.SolCount > 0:
        chosen = [r for r in range(len(tours)) if x[r].X > 0.5]
        ltl_ships = [i for i in I if y[i].X > 0.5]
        all_ltl = sum(L.values())
        total = model.ObjVal
        savings = all_ltl - total
        improvement = heuristic_cost - total
        improvement_pct = improvement / heuristic_cost if heuristic_cost else 0
        print(f"MILP savings vs heuristic: CAD {improvement:,.2f} ({improvement_pct:.2%})")

        # Assign real tractors: tours of one type on one day take the type's tractors in order of departure
        tour_rows, event_rows, used, plan = [], [], {}, []
        for r in sorted(chosen, key=lambda r: (tours[r]["day"], tours[r]["type"], simulate(TT[tours[r]["type"]], tours[r]["seq"])["depart"])):
            tr = tours[r]
            tt = TT[tr["type"]]
            res = simulate(tt, tr["seq"])
            k = used.get((tr["day"], tr["type"]), 0)
            used[(tr["day"], tr["type"])] = k + 1
            tractor = tt["ids"][k]
            ships = [I[j] for j in tr["ships"]]
            ltl_same = sum(L[i] for i in ships)
            peak_w = max(e["load_lb"] for e in res["events"]) / tt["capW"]
            peak_l = max(e["load_ft"] for e in res["events"]) / tt["capL"]
            # extra time from the end of pickup to the end of delivery compared with the direct trip (drive + delivery handling)
            ev = {(e["shipment"], e["kind"]): e for e in res["events"] if e["kind"] in ("P", "Q")}
            extra = {}
            for j in tr["ships"]:
                direct = DQ[PL[j]][QL[j]] + QD[j]
                extra[I[j]] = ((ev[I[j], "Q"]["end"] - ev[I[j], "P"]["end"]) - direct) / 4
            plan.append({"tt": tt, "ships": ships, "res": res, "peak_w": peak_w, "peak_l": peak_l, "extra": extra, "day": tr["day"]})
            if PRINT_TOURS:
                print(f"  Day {tr['day']} {tt['depot']} {tractor} ({tt['equip']}): "
                      + " ".join(f"{e['shipment']}{e['kind']}" for e in res["events"] if e["kind"] != "BREAK")
                      + f"   {res['miles']:.0f} mi   CAD {tr['cost']:,.2f}")
            tour_rows.append({"day": tr["day"], "depot": tt["depot"], "tractor": tractor, "driver": tt["drivers"][tractor],
                              "equipment": tt["equip"], "shipments": " ".join(ships),
                              "stop_sequence": " ".join(f"{e['shipment']}{e['kind']}" if e["kind"] != "BREAK" else "BREAK" for e in res["events"]),
                              "depart": res["depart"], "return": res["back"], "miles": res["miles"],
                              "drive_hours": res["drive"], "duty_hours": res["duty"],
                              "breaks": sum(1 for e in res["events"] if e["kind"] == "BREAK"),
                              "tour_cost": tr["cost"], "ltl_cost_same_shipments": ltl_same, "saving": ltl_same - tr["cost"],
                              "peak_weight_utilization": peak_w, "peak_length_utilization": peak_l})
            for s, e in enumerate(res["events"], start=1):
                event_rows.append({"day": tr["day"], "depot": tt["depot"], "tractor": tractor, "stop": s, "shipment": e["shipment"],
                                   "kind": e["kind"], "location": e["location"], "arrive": e["arrive"] / 4, "start": e["start"] / 4,
                                   "end": e["end"] / 4, "load_lb": e["load_lb"], "load_ft": e["load_ft"], "load_pallets": e["load_pallets"],
                                   "extra_vs_direct_hours": extra[e["shipment"]] if e["kind"] == "Q" else None})
        pd.DataFrame(tour_rows).to_csv("results/main_plan_tours.csv", index=False)
        pd.DataFrame(event_rows).to_csv("results/main_plan_events.csv", index=False)
        pd.DataFrame({"shipment": ltl_ships, "ltl_cost": [L[i] for i in ltl_ships],
                      "temperature": [shipments.loc[i, "temperature"] for i in ltl_ships],
                      "compatibility_group": [shipments.loc[i, "compatibility_group"] for i in ltl_ships]}).to_csv("results/main_plan_ltl.csv", index=False)

        n_ded = sum(1 for p in plan if len(p["ships"]) == 1)
        n_con = len(plan) - n_ded
        on_tours = sum(len(p["ships"]) for p in plan)
        extras = [v for p in plan for v in p["extra"].values()]
        reefer = sum(1 for p in plan if p["tt"]["chilled"])
        print(f"All-LTL baseline cost : CAD {all_ltl:>12,.2f}")
        print(f"Optimized plan cost   : CAD {total:>12,.2f}")
        print(f"Savings               : CAD {savings:>12,.2f}  ({(savings / all_ltl if all_ltl else 0):.2%} of all-LTL)")
        print(f"Shipments: {len(ltl_ships)} on LTL | {n_ded} on dedicated tours | "
              f"{on_tours - n_ded} on {n_con} consolidated tours  (REEFER tours: {reefer})")
        print(f"Chilled shipments on LTL: {sum(1 for i in ltl_ships if shipments.loc[i, 'temperature'] == 'chilled')} "
              f"of {sum(CHILLED)}")
        print(f"Total tour miles (incl. empty depot legs): {sum(p['res']['miles'] for p in plan):,.0f}")
        if plan:
            print(f"Utilization of tours (peak load / capacity): weight {sum(p['peak_w'] for p in plan) / len(plan):.1%}, "
                  f"floor length {sum(p['peak_l'] for p in plan) / len(plan):.1%}")
            print(f"Extra time pickup-end to delivery-end vs direct trip: average {sum(extras) / len(extras):.2f} h, max {max(extras):.2f} h")
        print(f"Breaks taken: {sum(1 for r in event_rows if r['kind'] == 'BREAK')}")
        gap = model.MIPGap
        status = "optimal" if model.Status == GRB.OPTIMAL else "time limit reached (best plan found)"
        print(f"Gurobi {'.'.join(map(str, gp.gurobi.version()))} | status {model.Status} ({status}) | "
              f"gap {gap:.4%} | solve time {runtime:.1f}s | tours in model {len(tours)}")
        print("Plan saved to results/main_plan_tours.csv, main_plan_events.csv, main_plan_ltl.csv")
    else:
        print("No feasible solution found, status =", model.Status)
