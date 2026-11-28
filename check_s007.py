# Tests the optimizer's claim that shipment S007 cannot go on any tour.

# Test 1: S007 as a dedicated round trip, using the direct drive times from the workbook.
# Test 2: the shortest driving possible, allowing detours through other facilities.

from checker import Checker

checker = Checker("data/project1_simplified.xlsx")

# Every location a truck can drive between: facilities (pickup/delivery sites) and depots
places = list(checker.fac.index) + list(checker.dep.index)

origin = checker.ship.loc["S007", "origin_id"]
destination = checker.ship.loc["S007", "destination_id"]
print("S007 goes from", origin, "to", destination)

# Test 1: dedicated round trip with the direct drive times
# goes: depot -> pickup -> delivery -> depot
print()
print("Direct round trip:")
for depot in ["D01", "D02"]:
    direct_hours = (checker.hr(depot, origin)
                    + checker.hr(origin, destination)
                    + checker.hr(destination, depot))
    print(depot, "direct drive time:", direct_hours, "h (limit", checker.max_drive, "h)")

# Test 2: shortest possible drive times, allowing detours

# Start with the direct drive time between every pair of places
fastest = {}
for a in places:
    for b in places:
        fastest[(a, b)] = checker.hr(a, b)

# Let the truck detour through any facility whenever that is faster.
# Trying every facility once as the "middle" stop to find the shortest routes.
# Only facilities are used as middle stops b/c a truck does not stop at a depot
# in the middle of a tour.
for middle in checker.fac.index:
    for a in places:
        for b in places:
            via_middle = fastest[(a, middle)] + fastest[(middle, b)]
            if via_middle < fastest[(a, b)]:
                fastest[(a, b)] = via_middle

# Shortest possible round trip with S007 from each depot
# Give S007 a more generous case: it ignores handling time, time windows and
# capacity, and assumes the truck can stop at any facility along the way.
# If even this exceeds the limit, S007 can never be on a tour.
# If it fits, the check_s007_partners.py search decides, because windows, shifts and
# the real partner shipments still have to work.
print()
print("Shortest possible with detours:")
for depot in ["D01", "D02"]:
    to_pickup = fastest[(depot, origin)]
    loaded = fastest[(origin, destination)]
    back_home = fastest[(destination, depot)]
    shortest_hours = to_pickup + loaded + back_home
    print(depot, "shortest possible drive time:", shortest_hours,
          "h (limit", checker.max_drive, "h)")