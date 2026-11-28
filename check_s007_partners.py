# Searches for any feasible tour that contains shipment S007.
# check_s007.py showed that S007 alone needs more than 8 h of driving, but that detours
# could bring the minimum under 8 h. So driving time alone does not settle it.
# This script settles it by trying every tour S007 could be part of and giving each one
# to the independent checker. If none passes, S007 cannot go on any tour.

import itertools
import pandas as pd
from checker import Checker

checker = Checker("data/project1_simplified.xlsx")

# A tour only carries shipments due on the same day, so partners must share S007's day
day = checker.ship.loc["S007", "day"]
same_day_others = []
for shipment_id in checker.ship.index:
    if checker.ship.loc[shipment_id, "day"] == day and shipment_id != "S007":
        same_day_others.append(shipment_id)

# Every group of partners S007 could travel with. A tour has at most 6 stops,
# which means at most 3 shipments: S007 alone, with one partner, or with two
partner_groups = [[]]                                   # no partner
for partner in same_day_others:
    partner_groups.append([partner])                    # one partner
for pair in itertools.combinations(same_day_others, 2):
    partner_groups.append(list(pair))                   # two partners


def orders(shipment_ids):
    """Every stop order in which each shipment is picked up before it is delivered."""
    # one pickup ("P") and one delivery ("Q") event per shipment
    all_events = []
    for s in shipment_ids:
        all_events.append((s, "P"))
    for s in shipment_ids:
        all_events.append((s, "Q"))

    # try every possible ordering of the events and keep only the valid ones
    for order in itertools.permutations(all_events):
        position = {}
        for index, event in enumerate(order):
            position[event] = index  # where each event sits in the order
        valid = True
        for s in shipment_ids:
            if position[(s, "P")] > position[(s, "Q")]:
                valid = False    # delivered before it was picked up
        if valid:
            yield order

def place(shipment_id, kind):
    """The facility where a pickup ('P') or a delivery ('Q') happens."""
    if kind == "P":
        return checker.ship.loc[shipment_id, "origin_id"]
    return checker.ship.loc[shipment_id, "destination_id"]

# The checker is built to audit a full plan, but here we only test one tour
# So it complains about things this script never filled in: the cost, the savings,
# the recorded miles and loads, and the 59 other shipments that are not in the plan.
# Those messages are not rule violations, so they are ignored.
# Any other message (a window, a capacity, the shift, driving or duty limit) is a real problem.
ignore = ["served 0 times", "tour_cost", "LTL comparison", "recorded"]

found = []      # feasible tours containing S007 (none expected)
tested = 0      # orders that got past the quick driving filter

for partners in partner_groups:
    shipment_ids = ["S007"] + partners

    for depot in ["D01", "D02"]:
        # tractors at one depot are identical, so the first one stands in for all of them
        tractor = checker.trac[checker.trac.home_depot_id == depot].index[0]

        for stop_order in orders(shipment_ids):

            # Add up the driving on the direct legs: depot -> stops -> depot.
            # Over 8 h means this order can never pass, so skip it
            route = [depot]
            for shipment_id, kind in stop_order:
                route.append(place(shipment_id, kind))
            route.append(depot)

            drive_total = 0
            for i in range(len(route) - 1):
                drive_total = drive_total + checker.hr(route[i], route[i + 1])
            if drive_total > checker.max_drive:
                continue
            tested = tested + 1

            # Build the schedule, every stop as early as possible
            clock = checker.trac.loc[tractor, "shift_start_hour"]   # leave at the start of the shift
            here = depot
            stop_rows = []

            for stop_number, (shipment_id, kind) in enumerate(stop_order, start=1):
                there = place(shipment_id, kind)
                clock = clock + checker.hr(here, there)             # drive to the stop

                if kind == "P":
                    window_open = checker.ship.loc[shipment_id, "pickup_open_hour"]
                    handling = checker.ship.loc[shipment_id, "pickup_service_hours"]
                else:
                    window_open = checker.ship.loc[shipment_id, "delivery_open_hour"]
                    handling = checker.ship.loc[shipment_id, "delivery_service_hours"]
                # the facility must be open too, so take the later opening time
                window_open = max(window_open, checker.fac.loc[there, "open_hour"])

                start = max(clock, window_open)      # arrive early -> wait for the window to open
                clock = start + handling             # service ends

                stop_rows.append({"day": day, "depot": depot, "tractor": tractor,
                                  "stop": stop_number, "shipment": shipment_id, "kind": kind,
                                  "location": there, "start": start, "end": clock,
                                  "load_lb": 0, "load_ft": 0, "load_pallets": 0})
                here = there

            # The truck leaves just early enough to reach the first stop, then drives home
            first_stop = stop_rows[0]
            depart = first_stop["start"] - checker.hr(depot, first_stop["location"])
            back = clock + checker.hr(here, depot)

            # Packaging it in the same format as the gurobi plan files
            stop_codes = []
            for shipment_id, kind in stop_order:
                stop_codes.append(shipment_id + kind)

            tour_table = pd.DataFrame([{
                "day": day, "depot": depot, "tractor": tractor,
                "shipments": " ".join(shipment_ids),
                "stop_sequence": " ".join(stop_codes),
                "depart": depart, "return": back, "miles": 0, "drive_hours": 0,
                "tour_cost": 0, "ltl_cost_same_shipments": 0, "saving": 0}])
            event_table = pd.DataFrame(stop_rows)
            empty_ltl = pd.DataFrame({"shipment": [], "ltl_cost": []})

            # Ask the checker whether this tour breaks any rule
            errors, _ = checker.check(tour_table, event_table, empty_ltl)

            real_errors = []
            for message in errors:
                is_ignored = False
                for word in ignore:
                    if word in message:
                        is_ignored = True
                if not is_ignored:
                    real_errors.append(message)

            # No real errors means this tour is feasible
            if len(real_errors) == 0:
                found.append((depot, stop_order))

print("orders tested after the driving filter:", tested)
print("feasible tours containing S007:", len(found))
for depot, stop_order in found[:5]:
    print(depot, stop_order)