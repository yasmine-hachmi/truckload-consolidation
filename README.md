# Truckload Consolidation Optimizer

Decides which freight shipments to consolidate onto a company truck fleet and which to send by LTL (less-than-truckload) carrier, minimizing total transportation cost. Built for MGSC 404 (Operations Research), McGill University, Fall 2026.

The approach:
1. Enumerate every feasible truck tour (up to 3 shipments on the simplified data, 4 on the main data) while enforcing time windows, capacity, driver hours, breaks, depot hours, temperature and compatibility rules, and LIFO loading.
2. Solve a set-partitioning MILP in Gurobi: each shipment goes on exactly one tour or on LTL, and each tractor runs at most one tour per day.
3. Audit the resulting plan with an independent checker that rebuilds every tour from the raw workbook and does not share code with the optimizer.

## Results

| Instance | Shipments | All-LTL cost (CAD) | Optimized cost (CAD) | Savings | Tours | On LTL |
|---|---|---|---|---|---|---|
| Simplified (3 days, 1 equipment type) | 60 | 93,298.35 | 36,246.15 | **61.15%** | 24 | 8 |
| Main (7 days, DRY + REEFER, breaks, LIFO) | 800 | 1,557,535.85 | 1,141,299.90 | **26.72%** | 168 | 493 |

Both plans pass the independent checker with 0 errors, and the recomputed totals match the optimizer's.

## Repository structure

```
├── gurobi_model.py          # Optimizer for the simplified instance (enumeration + MILP + savings heuristic)
├── gurobi_model_main.py     # Optimizer for the main instance (DFS tour search with pruning, breaks, LIFO, REEFER)
├── checker.py               # Independent feasibility and cost checker
├── run_tests.py             # 16 deliberately broken plans the checker must catch
├── audit_simplify.py        # Audits the simplified plan
├── audit_main.py            # Audits the main plan, including break-removal tests
├── audit_all_tours.py       # Audits every candidate tour the optimizer generated
├── check_arrive.py          # Diagnostic for arrival-time errors found in an earlier audit
├── check_s007.py            # Drive-time bounds for shipment S007
├── check_s007_partners.py   # Exhaustive search confirming S007 cannot go on any tour
├── data/                    # Input workbooks
└── results/                 # Exported plans (tours, stop-by-stop events, LTL list)
```

## How to run

Requires Python 3.9+ and a Gurobi license. The free academic license covers the main instance; the size-limited pip license does not.

```bash
pip install -r requirements.txt

python gurobi_model.py        # simplified instance -> results/plan_*.csv
python gurobi_model_main.py   # main instance       -> results/main_plan_*.csv (up to 15 min)

python run_tests.py           # checker self-test (expect 16 of 16 caught)
python audit_simplify.py      # expect 0 errors, total 36246.15
python audit_main.py          # expect 0 errors, total 1141299.9
```

Run every script from the repository root.

## Validation

- **Checker self-test:** 16 of 16 broken plans are caught (overload, missed window, double-booked tractor, teleporting, driving too fast, missing shipment, wrong cost, depot hours, shift end, driving/duty/stop limits, missing break, chilled freight on a dry van, mixed compatibility groups, LIFO).
- **Candidate-tour audit:** every tour the simplified optimizer enumerates is re-checked by the independent checker.
- **S007 claim:** the optimizer left S007 on LTL as infeasible for any tour. A direct round trip needs 9.0 h of driving against an 8 h limit. An exhaustive search over every partner group and stop order confirms no feasible tour exists.
