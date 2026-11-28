# Feeds every candidate tour from the gurobi enumeration into the independent checker.

# The optimizer lists all the tours it considers feasible (398 on the simplified file) and
# Gurobi then picks the cheapest combination. If the optimizer's feasibility rules had a bug,
# it could list a tour that is actually infeasible. This script tests each one with the checker.

# We import the gurobi only to get its list of tours but all the judging is done by
# checker.py, which doesn't use the optimizer's rules.

import pandas as pd
from checker import Checker
import gurobi_model

checker = Checker("data/project1_simplified.xlsx")

# Ask the optimizer for its candidate tours (about 15 seconds)
candidate_tours = gurobi_model.generate_tours()
print(len(candidate_tours), "tours to audit") # this should be 398

rejected = 0

for tour in candidate_tours:
    depot = tour["depot"]
    shipment_ids = list(tour["ships"])

    # The optimizer does not choose a specific tractor, only a depot, so use the first
    # tractor based at that depot. Tractors at one depot are identical
    tractor = checker.trac[checker.trac.home_depot_id == depot].index[0]

    # What the same shipments would cost on LTL (the checker also verifies this)
    ltl_same_shipments = sum(checker.ltl_cost(s) for s in shipment_ids)

    # --> Build a one-tour plan in the same format as the exported CSV files

    # The stop sequence as text, such as "S001P S002P S002Q S001Q"
    stop_codes = []
    for shipment_id, kind in tour["seq"]:
        stop_codes.append(shipment_id + kind)

    tour_table = pd.DataFrame([{
        "day": tour["day"],
        "depot": depot,
        "tractor": tractor,
        "shipments": " ".join(shipment_ids),
        "stop_sequence": " ".join(stop_codes),
        "depart": tour["depart"],
        "return": tour["back"],
        "miles": tour["miles"],
        "drive_hours": tour["drive"],
        "tour_cost": tour["cost"],
        "ltl_cost_same_shipments": ltl_same_shipments,
        "saving": ltl_same_shipments - tour["cost"],
    }])

    # One row per stop, numbered 1, 2, 3, ...
    event_rows = []
    stop_number = 1
    for event in tour["events"]:
        row = {"day": tour["day"], "depot": depot, "tractor": tractor, "stop": stop_number}
        row.update(event)   # adds shipment, kind, location, start, end and the loads
        event_rows.append(row)
        stop_number = stop_number + 1
    event_table = pd.DataFrame(event_rows)

    # This plan has no LTL shipments, so the LTL table is empty
    empty_ltl = pd.DataFrame({"shipment": [], "ltl_cost": []})

    # Run the checker on this one tour
    errors, _ = checker.check(tour_table, event_table, empty_ltl)

    # The checker also complains about every shipment missing from this one-tour plan
    # ("served 0 times"). Message is ignored b/c it's expected.
    real_errors = []
    for message in errors:
        if "served 0 times" not in message:
            real_errors.append(message)

    # Any other message means the checker found a rule that this tour breaks
    if len(real_errors) > 0:
        rejected = rejected + 1
        print(tour["day"], depot, shipment_ids, real_errors[:2]) # first two problems only

print(rejected, "of", len(candidate_tours), "tours rejected by the checker")