#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Created on Sun Nov  8 07:49:41 2026

@author: isaaccheung
"""
import sys
import time
import itertools
import pandas as pd
import gurobipy as gp
from gurobipy import GRB

# ----------------------------------------------------------------------
# 1. Read data
# ----------------------------------------------------------------------
# Edit DEFAULT_PATH. From a terminal you can also pass an .xlsx path as an argument
# (only arguments ending in .xlsx are used, so Jupyter/Spyder arguments are ignored).
DEFAULT_PATH = "data/project1_simplified.xlsx"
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
I = list(shipments.index)                              
H = sorted(tractors["home_depot_id"].unique())             
D = list(range(1, int(params["demand_days"]) + 1))         

# Parameters
miles_dict = {(a, b): m for a, b, m in zip(dist["from_id"], dist["to_id"], dist["distance_miles"])}
hours_dict = {(a, b): t for a, b, t in zip(dist["from_id"], dist["to_id"], dist["drive_hours"])}

def miles(a, b):
    """Miles from a to b (0 if same location)."""
    return 0.0 if a == b else miles_dict[(a, b)]

def drive(a, b):
    """Driving hours from a to b (0 if same location)."""
    return 0.0 if a == b else hours_dict[(a, b)]

eq = tractors["equipment_id"].iloc[0]                     
W_CAP = equipment.loc[eq, "weight_capacity_lb"]
L_CAP = equipment.loc[eq, "length_capacity_feet"]
P_CAP = equipment.loc[eq, "pallet_capacity"]
RATE = tl_costs.loc[eq, "linehaul_cad_per_mile"]
MIN_LINEHAUL = tl_costs.loc[eq, "minimum_linehaul_cad"]
EXTRA_STOP = tl_costs.loc[eq, "extra_stop_cad"]

MAX_DRIVE = driver_rules["max_drive_hours"]                
MAX_DUTY = driver_rules["max_duty_hours"]                   
MAX_STOPS = int(params["max_stops"])                        

n_tractors = tractors.groupby("home_depot_id").size().to_dict()        
tractor_ids = {h: list(tractors[tractors["home_depot_id"] == h]["tractor_id"]) for h in H}

# Depot hours and driver shift: take the intersection (C10)
START = {h: max(depots.loc[h, "open_hour"], tractors[tractors["home_depot_id"] == h]["shift_start_hour"].max()) for h in H}
END = {h: min(depots.loc[h, "close_hour"], tractors[tractors["home_depot_id"] == h]["shift_end_hour"].min()) for h in H}

# ----------------------------------------------------------------------
# 1b. Validate the data and the assumptions of this program
# ----------------------------------------------------------------------
def validate_data():
    assert shipments.index.is_unique, "duplicate shipment_id"
    assert (set(shipments["origin_id"]) | set(shipments["destination_id"])) <= set(facilities.index), "unknown facility in shipments"
    assert set(tractors["home_depot_id"]) <= set(depots.index), "unknown depot in tractors"
    assert (shipments[["weight_lb", "linear_feet", "pallets"]] > 0).all().all(), "weight, length and pallets must be positive"
    assert (shipments["pickup_open_hour"] < shipments["pickup_close_hour"]).all(), "pickup window out of order"
    assert (shipments["delivery_open_hour"] < shipments["delivery_close_hour"]).all(), "delivery window out of order"
    assert not dist.duplicated(["from_id", "to_id"]).any(), "duplicate directed pair in distance_matrix"
    places = list(facilities.index) + list(depots.index)
    missing = [(a, b) for a in places for b in places if a != b and (a, b) not in miles_dict]
    assert not missing, f"distance_matrix is missing {missing[:3]}"
    assert tractors["equipment_id"].nunique() == 1, "several equipment types: this program handles the simplified file only"
    same = tractors.groupby("home_depot_id")[["shift_start_hour", "shift_end_hour"]].nunique().max().max()
    assert same == 1, "shifts differ within a depot: C02 cannot just limit the number of tours"
    assert (shipments["temperature"] == "ambient").all() and shipments["compatibility_group"].nunique() == 1, \
        "chilled or mixed-compatibility freight: this program handles the simplified file only"
    assert params["lifo_required"] == 0, "lifo_required = 1: this program handles the simplified file only"

validate_data()

# ----------------------------------------------------------------------
# 2. LTL cost: L(i) = base cost x (1 + fuel surcharge); lower bounds inclusive, upper exclusive
# ----------------------------------------------------------------------
def ltl_cost(i):
    row = shipments.loc[i]
    d = miles(row["origin_id"], row["destination_id"])      
    match = ltl_rates[(ltl_rates["freight_class"] == row["freight_class"])
                      & (ltl_rates["weight_from_lb"] <= row["weight_lb"]) & (row["weight_lb"] < ltl_rates["weight_to_lb"])
                      & (ltl_rates["distance_from_miles"] <= d) & (d < ltl_rates["distance_to_miles"])]
    assert len(match) == 1, f"LTL rate match error for {i}" 
    return float(match.iloc[0]["base_cost_cad"] * (1 + match.iloc[0]["fuel_surcharge_pct"]))

L = {i: ltl_cost(i) for i in I}

# ----------------------------------------------------------------------
# 3. Tour feasibility (rules C04-C11)
# ----------------------------------------------------------------------
def event_info(i, kind):
    """Location, earliest start, latest finish and handling time of a pickup ('P') or delivery ('Q').
    The window is the intersection of the shipment window and the facility hours (C07)."""
    row = shipments.loc[i]
    if kind == "P":
        loc, lo, hi, dur = row["origin_id"], row["pickup_open_hour"], row["pickup_close_hour"], row["pickup_service_hours"]
    else:
        loc, lo, hi, dur = row["destination_id"], row["delivery_open_hour"], row["delivery_close_hour"], row["delivery_service_hours"]
    return loc, max(lo, facilities.loc[loc, "open_hour"]), min(hi, facilities.loc[loc, "close_hour"]), dur

# Pre-computed lookups (much faster than querying pandas inside the enumeration loops)
INFO = {(i, k): event_info(i, k) for i in I for k in ("P", "Q")}
WEIGHT = shipments["weight_lb"].to_dict()
LENGTH = shipments["linear_feet"].to_dict()
PALLETS = shipments["pallets"].to_dict()
DAY = shipments["day"].to_dict()

def check_route(h, seq):
    """seq is an ordered list of events, e.g. (('S001','P'), ('S002','P'), ('S002','Q'), ('S001','Q')).
    Simulates the tour with every stop started as early as possible. Returns the tour data if the
    tour is feasible, otherwise None."""
    t = START[h]                     
    cur = h
    total_miles = 0.0
    total_drive = 0.0
    load = [0.0, 0.0, 0.0]           
    events = []

    for (i, kind) in seq:
        loc, lo, hi, dur = INFO[(i, kind)]
        total_miles += miles(cur, loc)
        total_drive += drive(cur, loc)
        t += drive(cur, loc)           # C08 time propagation
        t = max(t, lo)                
        if t + dur > hi:         # C07 handling must finish inside the window
            return None
        sign = 1 if kind == "P" else -1
        load[0] += sign * WEIGHT[i]
        load[1] += sign * LENGTH[i]
        load[2] += sign * PALLETS[i]
        if load[0] > W_CAP or load[1] > L_CAP or load[2] > P_CAP:     # C06 three capacities
            return None
        events.append({"shipment": i, "kind": kind, "location": loc, "start": t, "end": t + dur,
                       "load_lb": load[0], "load_ft": load[1], "load_pallets": load[2]})
        t += dur
        cur = loc

    total_miles += miles(cur, h)       # C09 return to the home depot (empty miles are charged)
    total_drive += drive(cur, h)
    back = t + drive(cur, h)

    depart = events[0]["start"] - drive(h, events[0]["location"])    # leave later to avoid idling before the first stop
    if total_drive > MAX_DRIVE:              # C11 driving <= 8 h
        return None
    if back > END[h] or depart < START[h]:                # C10 depot hours / driver shift
        return None
    if back - depart > MAX_DUTY:             # duty <= 12 h
        return None
    return {"miles": total_miles, "drive": total_drive, "depart": depart, "back": back, "events": events}

def precedence_orders(sub):
    """C04 + C05: one pickup and one delivery per shipment, pickup before delivery."""
    ev = [(i, "P") for i in sub] + [(i, "Q") for i in sub]
    for perm in itertools.permutations(ev):
        position = {e: k for k, e in enumerate(perm)}
        if all(position[(i, "P")] < position[(i, "Q")] for i in sub):
            yield perm

def generate_tours():
    """Enumerate all feasible tours. For each (day, depot, set of shipments) keep only the cheapest feasible order."""
    tours = []
    for d in D:
        ids = [i for i in I if DAY[i] == d]                           # C04 same day
        for n in range(1, MAX_STOPS // 2 + 1):                        # C04 N = 2n <= 6
            for sub in itertools.combinations(ids, n):
                orders = list(precedence_orders(sub))                 # shared by both depots
                for h in H:
                    best = None
                    for seq in orders:
                        res = check_route(h, seq)
                        if res is None:
                            continue
                        cost = max(MIN_LINEHAUL, RATE * res["miles"]) + EXTRA_STOP * (2 * n - 2)
                        if best is None or cost < best["cost"]:
                            best = {"day": d, "depot": h, "ships": sub, "cost": cost, "seq": seq, **res}
                    if best is not None:
                        tours.append(best)
    return tours

def savings_heuristic(tours):
    """Rank profitable pairs by savings, then do the same for single shipments.
    Use the cheapest feasible schedule for each day and vehicle group.
    Break ties by day, shipment IDs, and vehicle group.
    """
    remaining = set(I)
    capacity = n_tractors
    used = {}
    selected = []
    candidates = []

    for tour in tours:
        if len(tour["ships"]) > 2:
            continue
        shipment_ids = tuple(sorted(tour["ships"]))
        saving = sum(L[i] for i in shipment_ids) - tour["cost"]
        if saving > 0:
            group = tour["depot"]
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
# 4. Gurobi model
# ----------------------------------------------------------------------
def solve(tours):
    R = range(len(tours))

    model = gp.Model("Consolidation")
    model.Params.MIPGap = 0              
    model.Params.OutputFlag = 0

    # Decision variables (binary)
    x = model.addVars(len(tours), vtype=GRB.BINARY, name="x")     
    y = model.addVars(I, vtype=GRB.BINARY, name="y")               

    # Objective: truckload tour costs + LTL costs
    model.setObjective(
        gp.quicksum(tours[r]["cost"] * x[r] for r in R) + gp.quicksum(L[i] * y[i] for i in I),
        GRB.MINIMIZE)

    # C01: every shipment is served exactly once
    tours_with = {i: [r for r in R if i in tours[r]["ships"]] for i in I}
    model.addConstrs((y[i] + gp.quicksum(x[r] for r in tours_with[i]) == 1 for i in I), name="C01")

    # C02: at most one tour per tractor per day
    tours_in = {(d, h): [r for r in R if tours[r]["day"] == d and tours[r]["depot"] == h] for d in D for h in H}
    model.addConstrs((gp.quicksum(x[r] for r in tours_in[d, h]) <= n_tractors[h] for d in D for h in H), name="C02")

    t0 = time.time()
    model.optimize()
    runtime = time.time() - t0
    return model, x, y, runtime

# ----------------------------------------------------------------------
# 5. Main: enumerate tours -> solve -> report
# ----------------------------------------------------------------------
if __name__ == "__main__":
    t_start = time.time()
    tours = generate_tours()
    print(f"Feasible tours enumerated: {len(tours)} ({time.time() - t_start:.1f}s)")

    model, x, y, runtime = solve(tours)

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
    print("Gurobi settings: MIPGap = 0")
    if model.Status == GRB.OPTIMAL:
        chosen = [r for r in range(len(tours)) if x[r].X > 0.5]
        ltl_ships = [i for i in I if y[i].X > 0.5]
        n_ded = sum(1 for r in chosen if len(tours[r]["ships"]) == 1)
        n_con = sum(1 for r in chosen if len(tours[r]["ships"]) >= 2)
        all_ltl = sum(L.values())
        total = model.ObjVal
        savings = all_ltl - total
        improvement = heuristic_cost - total
        improvement_pct = improvement / heuristic_cost if heuristic_cost else 0
        print(f"MILP savings vs heuristic: CAD {improvement:,.2f} ({improvement_pct:.2%})")

        # Assign tractor IDs (tractors at one depot are identical, so any order works) and export the plan
        tour_rows, event_rows, used = [], [], {}
        extra_hours = []
        print("\nSelected tours (P = pickup, Q = delivery):")
        for r in sorted(chosen, key=lambda r: (tours[r]["day"], tours[r]["depot"], tours[r]["depart"])):
            tr = tours[r]
            k = used.get((tr["day"], tr["depot"]), 0)
            used[(tr["day"], tr["depot"])] = k + 1
            tractor = tractor_ids[tr["depot"]][k]
            print(f"  Day {tr['day']} {tr['depot']} {tractor}: " + " ".join(f"{i}{kind}" for i, kind in tr["seq"])
                  + f"   {tr['miles']:.0f} mi   CAD {tr['cost']:,.2f}")
            ltl_same = sum(L[i] for i in tr["ships"])         
            stops = {(ev["shipment"], ev["kind"]): ev["end"] for ev in tr["events"]}
            tour_extra = {}
            for i in tr["ships"]:
                destination, _, _, delivery_hours = event_info(i, "Q")
                direct_hours = drive(shipments.loc[i, "origin_id"], destination) + delivery_hours
                tour_extra[i] = stops[i, "Q"] - stops[i, "P"] - direct_hours
            extra_hours.extend(tour_extra.values())
            peak_weight = max(ev["load_lb"] for ev in tr["events"]) / W_CAP
            peak_length = max(ev["load_ft"] for ev in tr["events"]) / L_CAP
            tour_rows.append({"day": tr["day"], "depot": tr["depot"], "tractor": tractor, "shipments": " ".join(tr["ships"]),
                              "stop_sequence": " ".join(f"{i}{kind}" for i, kind in tr["seq"]),
                              "depart": tr["depart"], "return": tr["back"], "miles": tr["miles"],
                              "drive_hours": tr["drive"], "tour_cost": tr["cost"],
                              "ltl_cost_same_shipments": ltl_same, "saving": ltl_same - tr["cost"],
                              "peak_weight_utilization": peak_weight, "peak_length_utilization": peak_length})
            for s, ev in enumerate(tr["events"], start=1):
                event_rows.append({"day": tr["day"], "depot": tr["depot"], "tractor": tractor, "stop": s, **ev,
                                   "extra_vs_direct_hours": tour_extra[ev["shipment"]] if ev["kind"] == "Q" else None})
        print("  Left on LTL:", ", ".join(ltl_ships))
        pd.DataFrame(tour_rows).to_csv("results/plan_tours.csv", index=False)
        pd.DataFrame(event_rows).to_csv("results/plan_events.csv", index=False)
        pd.DataFrame({"shipment": ltl_ships, "ltl_cost": [L[i] for i in ltl_ships]}).to_csv("results/plan_ltl.csv", index=False)

        print(f"All-LTL baseline cost : CAD {all_ltl:>12,.2f}")
        print(f"Optimized plan cost   : CAD {total:>12,.2f}")
        print(f"MONEY SAVED           : CAD {savings:>12,.2f}  ({(savings / all_ltl if all_ltl else 0):.2%} of all-LTL)")
        print(f"Shipments: {len(ltl_ships)} on LTL | {n_ded} on dedicated tours | "
              f"{sum(len(tours[r]['ships']) for r in chosen if len(tours[r]['ships']) >= 2)} on {n_con} consolidated tours")
        print(f"Total tour miles (incl. empty depot legs): {sum(tours[r]['miles'] for r in chosen):,.0f}")
        if tour_rows:
            avg_weight = sum(row["peak_weight_utilization"] for row in tour_rows) / len(tour_rows)
            avg_length = sum(row["peak_length_utilization"] for row in tour_rows) / len(tour_rows)
            print(f"Utilization (mean peak load / capacity): weight {avg_weight:.1%}, floor length {avg_length:.1%}")
            print(f"Extra time pickup-end to delivery-end vs direct trip: "
                  f"average {sum(extra_hours) / len(extra_hours):.2f} h, max {max(extra_hours):.2f} h")
        print(f"Gurobi {'.'.join(map(str, gp.gurobi.version()))} | status {model.Status} (optimal) | "
              f"gap {model.MIPGap:.4%} | solve time {runtime:.2f}s")
        print("Plan saved to results/plan_tours.csv, plan_events.csv, plan_ltl.csv")
    else:
        print("No optimal solution found, status =", model.Status)
