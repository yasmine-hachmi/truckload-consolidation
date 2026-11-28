# Audits the gurobi exported plan for the simplified file using the independent checker.
# The checker recalculates every claim in the plan from the workbook and lists each
# claim that does not hold. An empty error list means the plan passed.

import pandas as pd
from checker import Checker

chk = Checker("data/project1_simplified.xlsx")

tours  = pd.read_csv("results/plan_tours.csv")
events = pd.read_csv("results/plan_events.csv")
ltl    = pd.read_csv("results/plan_ltl.csv")

# Column names are what the checker expects
print(tours.columns.tolist())
print(events.columns.tolist())
print(ltl.columns.tolist())

# Audit the plan
errors, total = chk.check(tours, events, ltl, claimed_total=36246.15)

print()
print(len(errors), "errors")
print("recomputed total:", total)
for e in errors:
    print(" -", e)

# Quick summary
all_ltl = sum(chk.ltl_cost(s) for s in chk.ship.index)
print()
print("tours:", len(tours), "| LTL shipments:", len(ltl))
print("all-LTL baseline:", round(all_ltl, 2))
print("savings:", round(all_ltl - total, 2), f"({(all_ltl - total) / all_ltl:.2%})")