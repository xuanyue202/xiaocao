"""Cash/headroom constrained sizing must consider closer feasible board lots."""
import itertools
import math

import pytest

from xiaocao.live.book_b_allocation import BookBAllocationFacts, allocate_frozen_rows, validate_allocation_rows
from xiaocao.strategy.mode_switch import plan_board_lot_orders, target_weights


def test_single_active_uses_closest_affordable_quantity_inside_existing_fit_bounds():
    facts = BookBAllocationFacts(settled_nav=60000, available_cash=24000, current_open_exposure=36000)
    row = dict(code='600100.XSHG',mode='one',mode_state='ACTIVE',mode_exec_star=True,
               mode_trade_eligible=True,open=1.,basket_price=1.02)
    planned = allocate_frozen_rows([row], facts)
    price = planned[0]['execution_price']
    expected = math.floor(facts.cash_limit/(100*price*(1+facts.fee_rate)))*100
    assert planned[0]['mode_exec_planned_shares'] == expected
    total, _ = validate_allocation_rows(planned,facts)
    assert total <= facts.cash_limit and total >= facts.settled_nav*.25


@pytest.mark.parametrize('prices',[(1.,1.),(2.,3.),(1.,1.5,2.)])
def test_joint_cash_fit_matches_small_exhaustive_quantity_oracle(prices):
    nav, cash, fee = 6000., 2400., .0001
    rows=[dict(code=f'{600100+i}.XSHG',mode=f'm{i}',mode_state='ACTIVE',execution_price=p)
          for i,p in enumerate(prices)]
    weights=target_weights(['ACTIVE']*len(rows))
    lot_costs=[100*p*(1+fee) for p in prices]
    targets=[w*nav for w in weights]
    ranges=[range(max(1,math.ceil(.5*t/c)),math.floor(min(1.5*t,.5*nav)/c)+1)
            for t,c in zip(targets,lot_costs)]
    feasible=[]
    for quantities in itertools.product(*ranges):
        costs=[q*c for q,c in zip(quantities,lot_costs)]
        if sum(costs)<=cash+1e-6:
            feasible.append((sum(((c-t)/nav)**2 for c,t in zip(costs,targets)),-sum(costs)))
    expected=min(feasible)
    planned=plan_board_lot_orders(rows,nav=nav,cash_limit=cash,fee_rate=fee)
    assert len(planned)==len(rows)
    costs=[r['mode_exec_planned_cash_out'] for r in planned]
    actual=(sum(((c-t)/nav)**2 for c,t in zip(costs,targets)),-sum(costs))
    assert actual==pytest.approx(expected)
