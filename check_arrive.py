# Finds out why the checker reported 89 errors on the first main file audit
# All 89 said "arrives at X at <time> but earliest possible is <later time>"

# Test A: remove the arrive column. If the plan then passes with the same total, the
# arrive field was the only issue

# Test B: count the tours whose first-stop arrival is earlier than departure + drive time.
# If the count matches the 89 errors, the cause is confirmed


# Note: running this on the original plan files found errors. On the corrected files both
# tests print 0 errors and 0 bad first stops

import pandas as pd
from checker import Checker

checker = Checker("data/project1_main.xlsx")
tours  = pd.read_csv("results/main_plan_tours.csv")
events = pd.read_csv("results/main_plan_events.csv")
ltl    = pd.read_csv("results/main_plan_ltl.csv")

# Take away the arrive column
# The checker only looks at arrival times if the column is there.
# If it is the only problem, the errors should drop to 0.
no_arrive = events.drop(columns=["arrive"])
errors, total = checker.check(tours, no_arrive, ltl, claimed_total=1141299.90)
print("without the arrive column:", len(errors), "errors, total", total)

# Count first stops with an impossible arrival time 
bad_first_stops = 0

# stop number 1 is the first pickup of each tour
for _, stop in events[events.stop == 1].iterrows():

    # find the tour this stop belongs to (same tractor, same day)
    tour = tours[(tours.tractor == stop["tractor"]) & (tours.day == stop["day"])].iloc[0]

    # the earliest the truck could arrive is its departure time plus the drive from the depot
    drive = checker.hr(tour["depot"], stop["location"])
    earliest_arrival = tour["depart"] + drive

    # a recorded arrival before that is impossible (the small tolerance avoids rounding noise)
    if stop["arrive"] < earliest_arrival - 1e-6:
        bad_first_stops = bad_first_stops + 1

print("tours with an impossible first stop arrival:", bad_first_stops)