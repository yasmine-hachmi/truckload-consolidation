import pandas as pd
from checker import Checker

PATH = "data/project1_simplified.xlsx"
chk = Checker(PATH)

# the README's tour (S001 + S002 on T01)
tours = pd.DataFrame([{
    "day": 1, "depot": "D01", "tractor": "T01",
    "shipments": "S001 S002", "stop_sequence": "S001P S002P S002Q S001Q",
    "depart": 7.0, "return": 16.0, "miles": 350, "drive_hours": 7.0,
    "tour_cost": 1000.0, "ltl_cost_same_shipments": 2742.75, "saving": 1742.75}])

events = pd.DataFrame([
    [1, "D01", "T01", 1, "S001", "P", "F01",  8.0,  8.5, 22000, 16,  8],
    [1, "D01", "T01", 2, "S002", "P", "F02",  9.5, 10.0, 31000, 40, 20],
    [1, "D01", "T01", 3, "S002", "Q", "F04", 12.0, 12.5, 22000, 16,  8],
    [1, "D01", "T01", 4, "S001", "Q", "F03", 13.5, 14.0,     0,  0,  0]],
    columns=["day", "depot", "tractor", "stop", "shipment", "kind", "location",
             "start", "end", "load_lb", "load_ft", "load_pallets"])

others = [s for s in chk.ship.index if s not in ("S001", "S002")]
ltl = pd.DataFrame({"shipment": others,
                    "ltl_cost": [chk.ltl_cost(s) for s in others]})

# README test 1: the good plan must pass
errors, total = chk.check(tours, events, ltl)
print("README tour:", errors, total, "   (expect [] and 91555.6)")

# README test 2: the all-LTL plan must pass
all_ltl = pd.DataFrame({"shipment": list(chk.ship.index),
                        "ltl_cost": [chk.ltl_cost(s) for s in chk.ship.index]})
errors, total = chk.check(tours.iloc[0:0], events.iloc[0:0], all_ltl)
print("All-LTL:", errors, total, "   (expect [] and 93298.35)")

# bad-plan tests: each must be caught
def try_plan(name, expect_text, checker, t, e, l):
    errs, _ = checker.check(t, e, l)
    caught = any(expect_text in msg for msg in errs)
    print(f"{name:22}", "CAUGHT" if caught else "MISSED")
    return caught

results = []

# 1. overload: make a checker whose trailer holds only 10,000 lb
small = Checker(PATH)
small.eq["weight_capacity_lb"] = 10000
results.append(try_plan("overload", "over capacity", small, tours, events, ltl))

# 2. missed window: move S002's delivery to 20:00
e2 = events.copy()
e2.loc[2, "start"] = 20.0
e2.loc[2, "end"] = 20.5
results.append(try_plan("missed window", "outside window", chk, tours, e2, ltl))

# 3. double-booked tractor: the same tractor appears on two tours on day 1
t2 = pd.concat([tours, tours], ignore_index=True)
results.append(try_plan("double-booked tractor", "tours on day", chk, t2, events, ltl))

# 4. teleport: stop 2 happens at the wrong facility
e2 = events.copy()
e2.loc[1, "location"] = "F09"
results.append(try_plan("teleport", "should be", chk, tours, e2, ltl))

# 5. driving too fast: stop 2 starts right after stop 1 ends
e2 = events.copy()
e2.loc[1, "start"] = 8.5
e2.loc[1, "end"] = 9.0
results.append(try_plan("too fast", "earliest possible", chk, tours, e2, ltl))

# 6. a shipment is dropped from the plan
results.append(try_plan("shipment missing", "served 0 times", chk, tours, events, ltl.iloc[1:]))

# 7. wrong cost claimed
t2 = tours.copy()
t2.loc[0, "tour_cost"] = 1100.0
results.append(try_plan("wrong cost", "recomputed", chk, t2, events, ltl))

# more tests
# 8. departs before the depot opens
t2 = tours.copy()
t2.loc[0, "depart"] = 4.0
results.append(try_plan("depot closed", "outside depot hours", chk, t2, events, ltl))

# 9. returns after the shift ends
t2 = tours.copy()
t2.loc[0, "return"] = 23.0
results.append(try_plan("after shift end", "outside driver shift", chk, t2, events, ltl))

# 10. driving limit (the README tour drives 7 h, so a 5 h limit must fail)
c = Checker(PATH)
c.max_drive = 5
results.append(try_plan("driving limit", "driving", c, tours, events, ltl))

# 11. duty limit (the README tour is on duty 9 h)
c = Checker(PATH)
c.max_duty = 5
results.append(try_plan("duty limit", "duty", c, tours, events, ltl))

# 12. stop limit (the README tour has 4 stops)
c = Checker(PATH)
c.max_stops = 2
results.append(try_plan("stop limit", "more than", c, tours, events, ltl))

# 13. require a break after 1 hour of driving
c = Checker(PATH)
c.break_after = 1.0
results.append(try_plan("break required", "since last break", c, tours, events, ltl))

# 14. chilled freight on a non-chilled trailer
c = Checker(PATH)
c.ship["temperature"] = "chilled"
c.eq["chilled_capable"] = 0
results.append(try_plan("chilled on dry van", "non-chilled", c, tours, events, ltl))

# 15. S001 and S002 in different compatibility groups on the same truck
c = Checker(PATH)
c.ship.loc["S001", "compatibility_group"] = "food"
results.append(try_plan("mixed groups", "incompatible", c, tours, events, ltl))

# 16. LIFO: deliver S001 while S002 is still on board
# (the simplified workbook has lifo_required = 0, so turn the rule on for this test)
c = Checker(PATH)
c.lifo = 1
lifo_events = events.copy()
lifo_events.loc[2, ["shipment", "location"]] = ["S001", "F03"]
lifo_events.loc[3, ["shipment", "location"]] = ["S002", "F04"]
results.append(try_plan("LIFO", "LIFO violated", c, tours, lifo_events, ltl))

print(sum(results), "of", len(results), "bad plans caught")