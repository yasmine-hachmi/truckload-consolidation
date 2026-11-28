# Independent feasibility checker for the plan.

# Two inputs:
# the Excel workbook  --> (distances, windows, capacities, rates, limits)
# the plan files      --> (who rides which tour, when, and what it costs)

# The checker doesn't use the gurobi code and it recalculates every claim from the
# workbook and reports each claim that does not hold

import re
import pandas as pd

# 0.000001 to compare decimal numbers because an exact comparison can
# reject a valid plan (example: finish time of 12.50000000002 instead of 12.5) 
# "must not exceed" tests use value > limit + EPS
# "must not be earlier" tests use value < limit - EPS

EPS = 1e-6


class Checker:

    def __init__(self, workbook):
        """Read every sheet of the workbook once and keep it as lookup tables."""
        sheets = pd.read_excel(workbook, sheet_name=None)

        # set_index lets us look up a row by its ID, example: self.ship.loc["S001"]
        self.ship = sheets["shipments"].set_index("shipment_id")
        self.fac = sheets["facilities"].set_index("facility_id")
        self.dep = sheets["depots"].set_index("depot_id")
        self.trac = sheets["tractors"].set_index("tractor_id")
        self.eq = sheets["equipment"].set_index("equipment_id")
        self.tl = sheets["tl_costs"].set_index("equipment_id")
        self.rates = sheets["ltl_rates"]
        self.dist = sheets["distance_matrix"].set_index(["from_id", "to_id"])

        # Rules and limits from the workbook
        params = sheets["parameters"].set_index("parameter")["value"]
        rules = sheets["driver_rules"].set_index("parameter")["value"]
        self.max_stops = params["max_stops"]
        self.lifo = params["lifo_required"] # last-in-first-out loading
        self.max_drive = rules["max_drive_hours"]
        self.max_duty = rules["max_duty_hours"]

        # Break rule (for the main file only)... if the sheet has no break rule, never require a break.
        break_after = rules.get("break_after_drive_hours")
        if break_after is None or pd.isna(break_after):
            self.break_after = float("inf")
        else:
            self.break_after = break_after
        break_len = rules.get("break_hours")
        if break_len is None or pd.isna(break_len):
            self.break_len = 0.5
        else:
            self.break_len = break_len

        self.waiting = {}  # waiting hours for each tour, filled in by check()


    # Small lookups
    def mi(self, a, b):
        """Miles from a to b. Same place = 0, since the table has no row for that."""
        return 0.0 if a == b else float(self.dist.loc[(a, b), "distance_miles"])

    def hr(self, a, b):
        """Driving hours from a to b (already rounded up to 0.25 h in the sheet)."""
        return 0.0 if a == b else float(self.dist.loc[(a, b), "drive_hours"])

    def ltl_cost(self, s):
        """LTL price of shipment s: find the one matching rate band, add fuel surcharge."""
        row = self.ship.loc[s]
        distance = self.mi(row["origin_id"], row["destination_id"])   # direct distance
        table = self.rates
        # lower bounds are inclusive (<=), upper bounds exclusive (<)
        match = table[(table.freight_class == row["freight_class"])
                      & (table.weight_from_lb <= row["weight_lb"]) & (row["weight_lb"] < table.weight_to_lb)
                      & (table.distance_from_miles <= distance) & (distance < table.distance_to_miles)]
        return match.base_cost_cad.iloc[0] * (1 + match.fuel_surcharge_pct.iloc[0])

    # The actual audit that returns (list of error messages, recomputed total cost)
    # An empty list just means the plan passed every check.

    def check(self, tours, events, ltl, claimed_total=None):
        errors = []
        self.waiting = {}

        # BREAK rows have no shipment, so it set them aside for the shipment checks
        services = events[events.kind != "BREAK"]

        # Check 1: every shipment is served exactly once
        if not set(services.shipment) <= set(self.ship.index):
            return ["events contain unknown shipment IDs"], None
        # a shipment counts as served if it is on the LTL list or picked up on a tour
        served = list(ltl["shipment"]) + list(services[services.kind == "P"]["shipment"])
        counts = pd.Series(served).value_counts()
        for s in self.ship.index:
            if counts.get(s, 0) != 1:
                errors.append(f"{s} served {counts.get(s, 0)} times")

        # Check 2: LTL costs, which is recomputed from the rate table
        total = 0
        for _, row in ltl.iterrows():
            cost = self.ltl_cost(row["shipment"])
            total += cost
            if abs(cost - row["ltl_cost"]) > 0.01:
                errors.append(f"LTL cost wrong for {row['shipment']}")

        # Check 3: one tour per tractor per day
        tours_per_tractor_day = tours.groupby(["tractor", "day"]).size()
        for (tractor_id, day), count in tours_per_tractor_day.items():
            if count > 1:
                errors.append(f"tractor {tractor_id} has {count} tours on day {day}")

        # Check 4: rebuild each tour stop by stop
        for _, tour in tours.iterrows():
            tag = f"{tour['tractor']} day {tour['day']}"    # label used in every message
            if tours_per_tractor_day[(tour["tractor"], tour["day"])] > 1:
                continue   # double-booked: already reported, and its events are mixed together

            tractor = self.trac.loc[tour["tractor"]]
            equip = self.eq.loc[tractor["equipment_id"]] # capacities of this tractor's trailer
            depot = tractor["home_depot_id"]
            if depot != tour["depot"]:
                errors.append(f"{tag}: tractor's home depot is {depot}, plan says {tour['depot']}")
            # these two columns exist only in the newer plan format, so check them if present
            if "equipment" in tours.columns and tour["equipment"] != tractor["equipment_id"]:
                errors.append(f"{tag}: plan says equipment {tour['equipment']}, tractor has {tractor['equipment_id']}")
            if "driver" in tours.columns and tour["driver"] != tractor["driver_name"]:
                errors.append(f"{tag}: plan says driver {tour['driver']}, tractor's driver is {tractor['driver_name']}")

            # the stops of this tour, in order
            stops = events[(events.tractor == tour["tractor"]) & (events.day == tour["day"])]
            stops = stops.sort_values("stop")
            if len(stops) == 0 or list(stops.stop) != list(range(1, len(stops) + 1)):
                errors.append(f"{tag}: stop numbers are not 1..n")
                continue

            # only pickups and deliveries count toward the stop limit (not breaks)
            n_service = int((stops.kind != "BREAK").sum())
            if n_service > self.max_stops:
                errors.append(f"{tag}: more than {self.max_stops} stops")

            # the tour file and the events file must describe the same tour
            stop_codes = []
            for s, k in zip(stops.shipment, stops.kind):
                stop_codes.append("BREAK" if k == "BREAK" else f"{s}{k}")
            if re.findall(r"S\d+[PQ]|BREAK", str(tour["stop_sequence"])) != stop_codes:
                errors.append(f"{tag}: stop_sequence does not match events")
            if set(re.findall(r"S\d+", str(tour["shipments"]))) != set(stops[stops.kind != "BREAK"].shipment):
                errors.append(f"{tag}: shipments column does not match events")

            # Starting state: the truck leaves the depot empty at the planned time
            clock = tour["depart"]
            location = depot
            driven = 0.0              # total driving hours so far
            miles = 0.0
            since_break = 0.0         # driving hours since the last break
            wait_total = 0.0          # hours spent waiting for a window to open
            weight = length = pallets = 0.0     # what is on the truck right now
            on_board = []             # shipments currently on the truck, in loading order
            picked_up = set()

            for _, stop in stops.iterrows():

                # a break row: only timing matters
                if stop["kind"] == "BREAK":
                    if stop["location"] != location:
                        errors.append(f"{tag}: break at {stop['location']} but the truck is at {location}")
                    if stop["start"] < clock - EPS:
                        errors.append(f"{tag}: break starts at {stop['start']} before the truck is free at {clock}")
                    if stop["end"] - stop["start"] < self.break_len - EPS:
                        errors.append(f"{tag}: break is only {stop['end'] - stop['start']} h, needs {self.break_len} h")
                    clock = max(clock, stop["end"])
                    since_break = 0.0    # resets the break counter only, not the daily driving or duty totals
                    continue

                # a pickup or delivery row
                ship_id = stop["shipment"]
                shipment = self.ship.loc[ship_id]
                is_pickup = stop["kind"] == "P"

                # right day and right place?
                if shipment["day"] != tour["day"]:
                    errors.append(f"{tag}: {ship_id} belongs to day {shipment['day']}")
                if is_pickup:
                    expected_place = shipment["origin_id"]
                else:
                    expected_place = shipment["destination_id"]
                if stop["location"] != expected_place:
                    errors.append(f"{tag}: {ship_id} {stop['kind']} at {stop['location']}, should be {expected_place}")

                # drive to this stop. The break rule is checked before the leg is driven.
                leg = self.hr(location, stop["location"])
                if since_break + leg > self.break_after + EPS:
                    errors.append(f"{tag}: {since_break + leg} h of driving since last break before {stop['location']}")
                since_break += leg
                clock += leg  # clock is now the earliest possible arrival
                driven += leg
                miles += self.mi(location, stop["location"])

                # teleport check: service cannot start before the truck could have arrived
                if stop["start"] < clock - EPS:
                    errors.append(f"{tag}: starts {ship_id} at {stop['start']} but earliest possible is {clock}")
                wait_total += max(0.0, stop["start"] - clock)    # waiting = start later than arrival

                # the plan's own arrival time (newer plan format only)
                if "arrive" in stops.columns:
                    if stop["arrive"] < clock - EPS:
                        errors.append(f"{tag}: arrives at {ship_id} at {stop['arrive']} but earliest possible is {clock}")
                    if stop["start"] < stop["arrive"] - EPS:
                        errors.append(f"{tag}: service of {ship_id} starts before arrival")

                # handling time must match the shipment's service time
                if is_pickup:
                    handling = shipment["pickup_service_hours"]
                else:
                    handling = shipment["delivery_service_hours"]
                if abs(stop["end"] - stop["start"] - handling) > EPS:
                    errors.append(f"{tag}: handling time wrong for {ship_id}")

                # time window = shipment window AND facility hours (the tighter of each)
                if is_pickup:
                    window_open, window_close = shipment["pickup_open_hour"], shipment["pickup_close_hour"]
                else:
                    window_open, window_close = shipment["delivery_open_hour"], shipment["delivery_close_hour"]
                window_open = max(window_open, self.fac.loc[stop["location"], "open_hour"])
                window_close = min(window_close, self.fac.loc[stop["location"], "close_hour"])
                if stop["start"] < window_open - EPS or stop["end"] > window_close + EPS:
                    errors.append(f"{tag}: {ship_id} {stop['kind']} outside window [{window_open}, {window_close}]")

                # pickup before delivery, and loading order
                if is_pickup:
                    picked_up.add(ship_id)
                    on_board.append(ship_id)
                else:
                    if ship_id not in picked_up:
                        errors.append(f"{tag}: {ship_id} delivered before pickup")
                    # LIFO: only the most recently loaded shipment may be delivered
                    if self.lifo and on_board and on_board[-1] != ship_id:
                        errors.append(f"{tag}: LIFO violated at {ship_id}")
                    if ship_id in on_board:
                        on_board.remove(ship_id)

                # load on the truck after this stop, and the three capacity limits
                sign = 1 if is_pickup else -1       # a pickup adds load, a delivery removes it
                weight += sign * shipment["weight_lb"]
                length += sign * shipment["linear_feet"]
                pallets += sign * shipment["pallets"]
                if weight > equip["weight_capacity_lb"] + EPS:
                    errors.append(f"{tag}: weight {weight} over capacity")
                if length > equip["length_capacity_feet"] + EPS:
                    errors.append(f"{tag}: length {length} over capacity")
                if pallets > equip["pallet_capacity"] + EPS:
                    errors.append(f"{tag}: pallets {pallets} over capacity")
                # the load the plan recorded must match the recomputed load
                if (abs(stop["load_lb"] - weight) > EPS or abs(stop["load_ft"] - length) > EPS
                        or abs(stop["load_pallets"] - pallets) > EPS):
                    errors.append(f"{tag}: recorded load after {ship_id} differs from recomputed")

                # everything on board together must share temperature and compatibility group
                freight_types = set()
                for b in on_board:
                    freight_types.add((self.ship.loc[b, "temperature"], self.ship.loc[b, "compatibility_group"]))
                if len(freight_types) > 1:
                    errors.append(f"{tag}: incompatible freight on board together {sorted(freight_types)}")
                if shipment["temperature"] == "chilled" and equip["chilled_capable"] != 1:
                    errors.append(f"{tag}: chilled {ship_id} on non-chilled equipment")

                # service ends so the truck is now at this stop
                clock = stop["end"]
                location = stop["location"]

            if on_board:
                errors.append(f"{tag}: freight still on board at return")
            self.waiting[tag] = wait_total

            # drive home (a break may also be needed on this last leg)
            leg = self.hr(location, depot)
            if since_break + leg > self.break_after + EPS:
                errors.append(f"{tag}: {since_break + leg} h of driving since last break on the way home")
            clock += leg
            driven += leg
            miles += self.mi(location, depot)

            if tour["return"] < clock - EPS:
                errors.append(f"{tag}: returns at {tour['return']}, earliest possible {clock}")

            # depot hours, driver shift, driving limit and duty limit
            depot_row = self.dep.loc[depot]
            if tour["depart"] < depot_row["open_hour"] - EPS or tour["return"] > depot_row["close_hour"] + EPS:
                errors.append(f"{tag}: outside depot hours")
            if tour["depart"] < tractor["shift_start_hour"] - EPS or tour["return"] > tractor["shift_end_hour"] + EPS:
                errors.append(f"{tag}: outside driver shift")
            if driven > self.max_drive + EPS:
                errors.append(f"{tag}: driving {driven} h over limit")
            duty = tour["return"] - tour["depart"]     # duty = departure to return, includes waiting
            if duty > self.max_duty + EPS:
                errors.append(f"{tag}: duty {duty} h over limit")
            # the plan's own miles and driving time must match what was recomputed
            if abs(driven - tour["drive_hours"]) > EPS or abs(miles - tour["miles"]) > EPS:
                errors.append(f"{tag}: recorded miles/drive hours differ from recomputed")

            # cost of this tour: max(minimum, miles x rate) + fee for each event after the first two
            tl_row = self.tl.loc[tractor["equipment_id"]]
            cost = (max(tl_row["minimum_linehaul_cad"], miles * tl_row["linehaul_cad_per_mile"])
                    + max(0, n_service - 2) * tl_row["extra_stop_cad"])
            total += cost
            if abs(cost - tour["tour_cost"]) > 0.01:
                errors.append(f"{tag}: tour_cost {tour['tour_cost']} but recomputed {cost}")

            # the LTL price of the same shipments, and the saving, must also be right
            ltl_same = sum(self.ltl_cost(s) for s in stops[stops.kind == "P"].shipment)
            if abs(ltl_same - tour["ltl_cost_same_shipments"]) > 0.01 or abs(ltl_same - cost - tour["saving"]) > 0.01:
                errors.append(f"{tag}: LTL comparison or saving is wrong")

        # Check 5: grand total matches the gurobi's 
        if claimed_total is not None and abs(total - claimed_total) > 0.01:
            errors.append(f"total mismatch: claimed {claimed_total}, recomputed {round(total, 2)}")
        return errors, round(total, 2)