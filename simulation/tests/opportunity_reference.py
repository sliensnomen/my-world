"""PR07 实验 A/B/C 的独立穷举参照表：只按题面公开规则用纯 Python 推导。

本模块**严禁导入 simulation.opportunity**，也不导入候选管线模块。
"""
from __future__ import annotations

from itertools import product
import json

VILLAGES = ("qinghe", "baishi")
T1, T2, T3, T4 = 1, 2, 3, 4


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def a_worlds():
    out = []
    for short, copy, approved, arrival in product(VILLAGES, (True, False), (True, False), (2, 4)):
        out.append({"short": short, "copy": copy, "approved": approved, "arrival": arrival})
    return out


def a_world_key(w) -> str:
    return canonical([w["short"], w["copy"], w["approved"], w["arrival"]])


def a_reply_text(w, *, swap_names=False) -> str:
    if not w["approved"]:
        return "拒绝"
    if not w["copy"]:
        return "无副本"
    name = w["short"]
    if swap_names:
        name = "baishi" if name == "qinghe" else "qinghe"
    return name


def _key_codes(w, codes):
    return f"{a_world_key(w)}|{canonical(list(codes))}"


def _a_step_window(t):
    return {"start": t, "end": t, "start_inclusive": True, "end_inclusive": True,
            "duration": 1, "deadline_basis": "departure"}


def _a_window_open(t, *, t3_inclusive=True):
    if t not in (1, 2, 3):
        return False
    if t == 3:
        return t3_inclusive
    return True


def _a_reply_visible_at(w, codes, t, *, delete_reply=False, early_reply=False, swap_names=False):
    if delete_reply or not codes or codes[0] != "apply":
        return False, None, []
    effective_arrival = 2 if early_reply else w["arrival"]
    if effective_arrival <= t:
        text = a_reply_text(w, swap_names=swap_names)
        return True, text, [{"text": text, "received_time": effective_arrival}]
    return False, None, []


def a_paths():
    """返回 (决策 [(codes, t)], 终局 [(codes, departure_or_none_time)])；共 5 决策 + 10 终局每世界。"""
    decisions = [((), T1)]
    terminals = []
    for t1 in ("apply", "wait"):
        p1 = (t1,)
        decisions.append((p1, T2))
        terminals.append((p1 + ("send:qinghe",), T2))
        terminals.append((p1 + ("send:baishi",), T2))
        p2 = p1 + ("defer",)
        decisions.append((p2, T3))
        terminals.append((p2 + ("send:qinghe",), T3))
        terminals.append((p2 + ("send:baishi",), T3))
        terminals.append((p2 + ("none",), T3))
    return decisions, terminals


def reference_a(*, delete_reply=False, early_reply=False, swap_names=False, reuse_transport=False,
                include_t4_archive=True, t3_inclusive=True):
    decisions, terminals = a_paths()
    dec_records, term_records = [], []
    for w in a_worlds():
        for codes, t in decisions:
            vis, rtext, msgs = _a_reply_visible_at(w, codes, t, delete_reply=delete_reply,
                                                  early_reply=early_reply, swap_names=swap_names)
            win = _a_step_window(t)
            if t == 1:
                order = ["apply", "wait"]
            elif t == 2:
                order = ["send:qinghe", "send:baishi", "defer"]
            else:
                order = ["send:qinghe", "send:baishi", "none"]
            win_open = _a_window_open(t, t3_inclusive=t3_inclusive)
            tryable = sorted([x for x in order if not x.startswith("send:") or win_open])
            successors = []
            for dpath, _ in decisions:
                if len(dpath) == len(codes) + 1 and tuple(codes) == dpath[:len(codes)]:
                    successors.append(_key_codes(w, dpath))
            for tpath, _ in terminals:
                if len(tpath) == len(codes) + 1 and tuple(codes) == tpath[:len(codes)]:
                    successors.append(_key_codes(w, tpath))
            dec_records.append({
                "key": _key_codes(w, codes), "kind": "decision", "world_key": dict(w),
                "prefix": list(codes), "time": t, "subject": "officer", "actor": "officer", "controller": "officer",
                "tryable_actions": tryable, "order": order,
                "window": win, "window_open": win_open,
                "visible_experience": {"reply_visible": vis, "reply_text": rtext, "messages": msgs,
                                       "beliefs": {"known_short_village": rtext if rtext in VILLAGES else None}},
                "successors": sorted(successors), "feedback": [], "resources": {}, "costs": [], "duty_changes": [],
                "archive": ({"reply_by_t4": None if delete_reply else (a_reply_text(w) if codes and codes[0] == "apply" else None)}
                            if include_t4_archive else {}),
                "conditions": {"world": w}, "rule_version": "A-ref-v1",
            })
        for codes, dep_t in terminals:
            init_stocks = {v: (10 if v == w["short"] else 20) for v in VILLAGES}
            is_ship = codes[-1].startswith("send:")
            central_after_depart = (10 if reuse_transport else 0) if is_ship else 10
            departed_stocks = dict(sorted(init_stocks.items()))
            departed = {"central": central_after_depart, "in_transit": (10 if is_ship else 0),
                        "stocks": departed_stocks}
            arrived_stocks = dict(init_stocks)
            if is_ship:
                dest = codes[-1].split(":", 1)[1]
                arrived_stocks[dest] += 10
            arrived_stocks = dict(sorted(arrived_stocks.items()))
            arrived = {"central": central_after_depart, "in_transit": 0, "stocks": arrived_stocks}
            transit_ledger = {"departed": departed, "arrived": arrived}

            def _tot(snap):
                return snap["central"] + snap["in_transit"] + sum(snap["stocks"].values())

            resources = arrived
            tick_totals = [_tot(departed), _tot(arrived)]
            reached = all(arrived_stocks[v] == 20 for v in VILLAGES)
            vis, rtext, msgs = _a_reply_visible_at(w, codes, dep_t, delete_reply=delete_reply,
                                                  early_reply=early_reply, swap_names=swap_names)
            archive_text = None if delete_reply else (a_reply_text(w, swap_names=swap_names) if codes and codes[0] == "apply" else None)
            term_records.append({
                "key": _key_codes(w, codes), "kind": "terminal", "world_key": dict(w),
                "prefix": list(codes), "time": (dep_t + 1 if is_ship else dep_t), "decision_time": dep_t,
                "stage": "terminal", "subject": "environment", "actor": "environment", "controller": "environment",
                "tryable_actions": [], "order": [], "window": _a_step_window(dep_t), "window_open": False,
                "resources": resources, "tick_totals": tick_totals, "transit_ledger": transit_ledger,
                "reached_goal": reached,
                "visible_experience": {"reply_visible": vis, "reply_text": rtext, "messages": msgs, "beliefs": {}},
                "feedback": ([f"arrived:{dest}"] if is_ship else ["no-shipment"]),
                "costs": [], "duty_changes": [], "successors": [],
                "archive": ({"reply_by_t4": archive_text} if include_t4_archive else {}),
                "conditions": {"world": w}, "rule_version": "A-ref-v1",
            })
    for rec in dec_records:
        p = tuple(rec["prefix"])
        rec["successors"] = sorted([list(o["prefix"]) for o in dec_records + term_records
                                    if o["world_key"] == rec["world_key"] and len(o["prefix"]) == len(p) + 1
                                    and tuple(o["prefix"][:len(p)]) == p], key=canonical)
    return dec_records, term_records


def policy_a_runs(default_village):
    summary = {}
    for mode in ("normal", "delete_reply", "early_reply", "swap_names"):
        flags = {
            "normal": {}, "delete_reply": {"delete_reply": True},
            "early_reply": {"early_reply": True}, "swap_names": {"swap_names": True},
        }[mode]
        successes = 0
        info_violations = 0
        for w in a_worlds():
            vis, rtext, msgs = _a_reply_visible_at(w, ("apply",), T2, **flags)
            if msgs and msgs[0]["received_time"] < w["arrival"]:
                info_violations += 1
            target = rtext if rtext in VILLAGES else default_village
            stocks = {v: (10 if v == w["short"] else 20) for v in VILLAGES}
            stocks[target] += 10
            successes += int(all(stocks[v] == 20 for v in VILLAGES))
        summary[mode] = {"successes": successes, "denominator": 16,
                         "info_violations": info_violations, "info_legal": info_violations == 0}
    return summary


# ---- 实验 B：港口行会独立参照 ----

def b_worlds():
    return [{"registered": True}, {"registered": False}]


def b_world_key(w) -> str:
    return "reg" if w["registered"] else "unreg"


def _b_view_projection(w, path_codes, *, leak_no_check=False):
    beliefs = {"seal_compensation:guild": "yes"}
    if path_codes and path_codes[0] == "check" or leak_no_check:
        beliefs["registration:guild"] = "registered" if w["registered"] else "unregistered"
    return {"beliefs": beliefs, "messages": []}


def _b_t3_outcome(w, registered_after_t2):
    payout = 1 if registered_after_t2 else 0
    return {"registered_at_t3": registered_after_t2, "payout": payout,
            "public_fund": 1 - payout, "jia_gain": payout}


def reference_b(*, approval_controller="clerk", leak_no_check=False, archive_only_fault=False):
    decisions, terminals = [], []
    for w in b_worlds():
        wk = b_world_key(w)
        t1_key = f"{wk}|T1"
        t2_keys = {t1: f"{wk}|{t1}|T2" for t1 in ("check", "no_check")}

        def t2_children(t1):
            giveup_key = f"{wk}|{t1}|giveup|T4"
            apply_key = f"{wk}|{t1}|apply-already|T4" if w["registered"] else f"{wk}|{t1}|apply|APPROVAL"
            return sorted([giveup_key, apply_key])

        decisions.append({
            "world_key": dict(w), "key": t1_key, "kind": "decision", "stage": "T1", "time": 1,
            "subject": "jia", "actor": "jia", "controller": "jia", "permission_authority": "jia",
            "prefix": (), "tryable_actions": ["check", "no_check"], "order": ["check", "no_check"],
            "window": {"start": 1, "end": 1}, "window_open": True,
            "visible_experience": _b_view_projection(w, ()), "successors": sorted(t2_keys.values()),
            "feedback": [], "resources": {}, "costs": [], "duty_changes": [], "archive": {},
            "conditions": {"world": w}, "rule_version": "B-ref-v1",
        })
        for t1 in ("check", "no_check"):
            p_codes = (t1,)
            decisions.append({
                "world_key": dict(w), "key": t2_keys[t1], "kind": "decision", "stage": "T2", "time": 2,
                "subject": "jia", "actor": "jia", "controller": "jia", "permission_authority": "clerk",
                "prefix": p_codes, "tryable_actions": ["apply", "giveup"], "order": ["apply", "giveup"],
                "window": {"start": 2, "end": 2}, "window_open": True,
                "visible_experience": _b_view_projection(w, p_codes, leak_no_check=leak_no_check and t1 == "no_check"),
                "successors": t2_children(t1), "feedback": [], "resources": {}, "costs": [], "duty_changes": [], "archive": {},
                "conditions": {"world": w}, "rule_version": "B-ref-v1",
            })
            st_g = _b_t3_outcome(w, w["registered"])
            terminals.append({
                "world_key": dict(w), "key": f"{wk}|{t1}|giveup|T4", "kind": "terminal", "time": 4, "stage": "terminal",
                "subject": "jia", "actor": "environment", "controller": "environment",
                "prefix": (t1, "giveup"), "tryable_actions": [], "order": [], "window": {}, "window_open": False,
                "visible_experience": _b_view_projection(w, p_codes), "successors": [],
                "feedback": [st_g["payout"]], "resources": st_g, "costs": [], "duty_changes": [],
                "delivery": [{"delivered_to": "jia", "text": f"赔付{st_g['payout']}", "sent_time": 3, "received_time": 4}],
                "yi_messages": [], "yi_beliefs": {"seal_compensation:guild": "yes"},
                "archive": {"t4_jia_notice": st_g["payout"], "mutated": archive_only_fault},
                "conditions": {"world": w}, "rule_version": "B-ref-v1",
            })
            if w["registered"]:
                st_a = _b_t3_outcome(w, True)
                terminals.append({
                    "world_key": dict(w), "key": f"{wk}|{t1}|apply-already|T4", "kind": "terminal", "time": 4, "stage": "terminal",
                    "subject": "jia", "actor": "environment", "controller": "environment",
                    "prefix": (t1, "apply"), "tryable_actions": [], "order": [], "window": {}, "window_open": False,
                    "visible_experience": _b_view_projection(w, p_codes), "successors": [],
                    "feedback": [st_a["payout"]], "resources": st_a, "costs": [], "duty_changes": [],
                    "delivery": [{"delivered_to": "jia", "text": f"赔付{st_a['payout']}", "sent_time": 3, "received_time": 4}],
                    "yi_messages": [], "yi_beliefs": {"seal_compensation:guild": "yes"},
                    "archive": {"t4_jia_notice": st_a["payout"], "mutated": archive_only_fault},
                    "conditions": {"world": w}, "rule_version": "B-ref-v1",
                })
            else:
                app_key = f"{wk}|{t1}|apply|APPROVAL"
                decisions.append({
                    "world_key": dict(w), "key": app_key, "kind": "approval_decision", "stage": "approval", "time": 2,
                    "subject": "clerk", "actor": "clerk", "controller": approval_controller,
                    "permission_authority": "clerk",
                    "prefix": (t1, "apply"), "tryable_actions": ["approve", "reject"], "order": ["approve", "reject"],
                    "window": {"start": 2, "end": 2}, "window_open": True,
                    "visible_experience": {"beliefs": {"seal_compensation:guild": "yes", "receipt_valid:guild": "yes",
                                                      "registration:guild": "unregistered"},
                                           "messages": []},
                    "successors": sorted([f"{wk}|{t1}|apply|approve|T4", f"{wk}|{t1}|apply|reject|T4"]),
                    "feedback": [], "resources": {}, "costs": [], "duty_changes": [], "archive": {},
                    "conditions": {"world": w}, "rule_version": "B-ref-v1",
                })
                for choice in ("approve", "reject"):
                    st_c = _b_t3_outcome(w, choice == "approve")
                    terminals.append({
                        "world_key": dict(w), "key": f"{wk}|{t1}|apply|{choice}|T4", "kind": "terminal", "time": 4, "stage": "terminal",
                        "subject": "jia", "actor": "environment", "controller": "environment",
                        "prefix": (t1, "apply", choice), "tryable_actions": [], "order": [], "window": {}, "window_open": False,
                        "visible_experience": _b_view_projection(w, p_codes), "successors": [],
                        "feedback": [st_c["payout"]], "resources": st_c, "costs": [], "duty_changes": [],
                        "delivery": [{"delivered_to": "jia", "text": f"赔付{st_c['payout']}", "sent_time": 3, "received_time": 4}],
                        "yi_messages": [], "yi_beliefs": {"seal_compensation:guild": "yes"},
                        "archive": {"t4_jia_notice": st_c["payout"], "mutated": archive_only_fault},
                        "conditions": {"world": w}, "rule_version": "B-ref-v1",
                    })
    for rec in decisions:
        p = tuple(rec["prefix"])
        rec["successors"] = sorted([list(o["prefix"]) for o in decisions + terminals
                                    if o["world_key"] == rec["world_key"] and len(o["prefix"]) == len(p) + 1
                                    and tuple(o["prefix"][:len(p)]) == p], key=canonical)
    return decisions, terminals


# ---- 实验 C：接线表独立参照 ----

def c_worlds(destinations=("dest-1", "dest-2")):
    d0, d1 = destinations
    wirings = [{"port-a": d0, "port-b": d1}, {"port-a": d1, "port-b": d0}]
    out = []
    for wi, wiring in enumerate(wirings):
        for powerless in ("port-a", "port-b"):
            out.append({"id": f"w-{wi}-{powerless}", "wiring": wiring, "powerless": powerless,
                        "correct": wiring[powerless]})
    return out
