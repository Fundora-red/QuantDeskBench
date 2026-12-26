"""Standard 60s TWAP baseline (with 25/60 bps marketable limit collar and legal odd-lot sell clearing)."""
import math


class Policy:
    def initialize(self, config):
        cfg = dict(config or {})
        self.interval_ms = int(cfg.get("schedule_interval_ms", 60000))
        self.step_ms = int(cfg.get("step_ms", 10000))
        if self.interval_ms <= 0:
            raise ValueError("schedule_interval_ms must be positive")

    def on_step(self, observation):
        now = int(observation["ts_ms"])
        orders = []
        for parent in observation["parents"]:
            start, end = int(parent["start_ms"]), int(parent["end_ms"])
            if end <= start:
                raise ValueError("Invalid parent window")
            if not (start <= now < end):
                continue
            elapsed = now - start
            is_slot_boundary = (elapsed % self.interval_ms) < self.step_ms
            is_last_minute = (end - now) <= self.interval_ms
            if not (is_slot_boundary or is_last_minute):
                continue
            side = parent["side"]
            if side not in ("buy", "sell"):
                raise ValueError("Invalid side")
            target = int(parent["target_qty"])
            filled, live = int(parent["filled_qty"]), int(parent["open_qty"])
            step, minimum = int(parent["quantity_step"]), int(parent["min_order_qty"])
            capacity = int(parent["available_participation_qty"])
            allow_odd_sell = bool(parent.get("allow_odd_lot_sell_clear", True))
            if target <= 0 or min(filled, live, capacity) < 0 or min(step, minimum) <= 0:
                raise ValueError("Invalid quantity state")

            committed = filled + live
            rem = max(0, target - committed)
            if rem <= 0:
                continue
            slots = max(1, (end - start + self.interval_ms - 1) // self.interval_ms)
            due_slots = min(slots, elapsed // self.interval_ms + 1)
            desired = target if due_slots >= slots else (target * due_slots) // slots
            qty = min(max(0, desired - committed), rem, capacity)
            if qty <= 0:
                continue

            if side == "sell" and allow_odd_sell and qty == rem:
                pass
            elif qty >= minimum:
                if step > 1:
                    qty = minimum + ((qty - minimum) // step) * step
            else:
                continue

            touch = float(parent["ask1"] if side == "buy" else parent["bid1"])
            lower, upper = float(parent["lower_price_limit"]), float(parent["upper_price_limit"])
            if not all(math.isfinite(x) for x in (touch, lower, upper)):
                continue
            if touch <= 0 or not (lower <= touch <= upper):
                continue
            collar_bps = 60.0 if is_last_minute else 25.0
            if side == "buy":
                price = min(upper, round(touch * (1.0 + collar_bps / 10000.0) + 0.01, 2))
            else:
                price = max(lower, round(touch * (1.0 - collar_bps / 10000.0) - 0.01, 2))

            avail_cash = float(parent.get("available_cash", parent.get("cash", 1e18)))
            if side == "buy" and (qty * price * 1.00016 + 1.5) > avail_cash:
                qty = int(max(0.0, avail_cash - 1.5) / (price * 1.00016))
                if step > 1 and qty >= minimum:
                    qty = minimum + ((qty - minimum) // step) * step
                if qty < minimum:
                    continue

            orders.append({
                "action": "place",
                "parent_id": parent["parent_id"],
                "side": side,
                "qty": int(qty),
                "limit_price": price,
                "time_in_force": "IOC",
            })
        return orders
