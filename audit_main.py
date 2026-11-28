# Audits the gurobi exported plan for the main file using the independent checker.
# The checker recalculates every claim in the plan from the workbook and lists each
# claim that does not hold. An empty error list means the plan passed.

import time
import pandas as pd
from checker import Checker

WORKBOOK = "data/project1_main.xlsx"
CLAIMED_TOTAL = 1141299.90  # "Optimized plan cost" printed by the gurobi run

# The three plan files from the main run
TOURS_FILE = "results/main_plan_tours.csv"
EVENTS_FILE = "results/main_plan_events.csv"
LTL_FILE = "results/main_plan_ltl.csv"

start_time = time.time()

# Load the workbook (all the rules) and the three plan files
checker = Checker(WORKBOOK)
tours  = pd.read_csv(TOURS_FILE)
events = pd.read_csv(EVENTS_FILE)
ltl    = pd.read_csv(LTL_FILE)

# Confirm the files have the columns the checker reads
print(tours.columns.tolist())
print(events.columns.tolist())
print(ltl.columns.tolist())

# Auditing the plan
errors, total = checker.check(tours, events, ltl, claimed_total=CLAIMED_TOTAL)
run_seconds = time.time() - start_time

print()
print(len(errors), "errors")      # 0 means no rule was broken
print("recomputed total:", total)    # should equal the optimizer's total
for message in errors[:30]:          # first 30 only, in case there are many
    print(" -", message)

# summary numbers for the report
all_ltl = 0
for shipment_id in checker.ship.index:
    all_ltl = all_ltl + checker.ltl_cost(shipment_id)
savings = all_ltl - total

print()
print("tours:", len(tours), "| LTL shipments:", len(ltl))
print("all-LTL baseline:", round(all_ltl, 2))
print("savings:", round(savings, 2), f"({savings / all_ltl:.2%})")

# Main file extras
# Tractor-days used: each tractor can run at most one tour per day
tractor_days = len(tours.groupby(["tractor", "day"]))
available = len(checker.trac) * int(tours["day"].max())
print("tractor-days used:", tractor_days, "of", available)

# Tours by equipment type (DRY or REEFER)
print(tours["equipment"].value_counts().to_string())

# Driver breaks: the break rule only matters on the main file
print("breaks in plan:", int((events.kind == "BREAK").sum()))

# Waiting time was tracked by the checker while it audited
print("total waiting hours:", round(sum(checker.waiting.values()), 2))
print("checker run time:", round(run_seconds, 2), "s")

# Testing the break check on the real plan
# Only possible because this plan contains break rows
if (events.kind == "BREAK").any():

    # Remove every break row... tours that needed a break should now be flagged
    no_breaks = events[events.kind != "BREAK"].copy()
    no_breaks["stop"] = no_breaks.groupby(["day", "tractor"]).cumcount() + 1
    test_errors, _ = checker.check(tours, no_breaks, ltl)
    caught = False
    for message in test_errors:
        if "since last break" in message:
            caught = True
    print("breaks removed ->", "CAUGHT" if caught else "MISSED")

    # Shorten every break to 15 minutes. The checker should say they are too short
    short_breaks = events.copy()
    is_break = short_breaks.kind == "BREAK"
    short_breaks.loc[is_break, "end"] = short_breaks.loc[is_break, "start"] + 0.25
    test_errors, _ = checker.check(tours, short_breaks, ltl)
    caught = False
    for message in test_errors:
        if "break is only" in message:
            caught = True
    print("short breaks   ->", "CAUGHT" if caught else "MISSED")