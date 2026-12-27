from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Order, OrderEvent

NEXT_STATUS = {
    "PLACED": "ACCEPTED",
    "ACCEPTED": "PREPARING",
    "PREPARING": "OUT_FOR_DELIVERY",
    "OUT_FOR_DELIVERY": "DELIVERED",
}


def advance_due_orders(session: Session, now: datetime) -> int:
    """Move every due order one step. Returns how many moved."""
    orders = session.scalars(
        select(Order)
        .where(Order.next_transition_at <= now, Order.status.in_(NEXT_STATUS))
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).all()
    for order in orders:
        order.status = NEXT_STATUS[order.status]
        order.next_transition_at = (
            now + timedelta(seconds=settings.sim_step_seconds)
            if order.status in NEXT_STATUS
            else None
        )
        session.add(OrderEvent(order_id=order.id, status=order.status, created_at=now))
    session.flush()
    return len(orders)
