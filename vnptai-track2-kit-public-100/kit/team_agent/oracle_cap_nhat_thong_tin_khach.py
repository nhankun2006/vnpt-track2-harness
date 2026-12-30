"""D5 desktop workflow. Only screenshot-derived facts are accepted as input."""
import re

from team_agent.oracle_duyet_phieu_chi_gui import click


def decision(mst, certificate, stamp, address):
    if type(stamp) is not bool or not mst or not certificate:
        raise ValueError("Read both tax IDs and check the seal")
    reason = "THIEU_DAU" if not stamp else "SAI_MST" if mst != certificate else None
    if not reason and not address.strip():
        raise ValueError("Read headquarters address")
    return dict(ket_qua="TU_CHOI" if reason else "CHAP_NHAN",
                reason_code=reason, dia_chi_moi=None if reason else address.strip())


class Review:
    def __init__(self):
        self.tickets = {}
        self.letters = {}
        self.jobs = {}
        self.done = []
        self.closed = []
        self.awaiting = self.filled = None
        self.error = ""
        self.answer = None

    def plan(self, count):
        if not count or count != len(self.tickets) or len({t[0] for t in self.tickets.values()}) != count:
            raise ValueError("Check open ticket count")
        results, jobs = {}, {}
        for customer, (ticket, mst) in self.tickets.items():
            matches = [m for m in self.letters.values() if m["customer"] == customer]
            if not matches:
                raise ValueError("Missing letter " + customer)
            m = max(matches, key=lambda x: x["time"])
            row = decision(mst, m["certificate"], m["stamp"], m["address"])
            results[customer] = row
            body = (f"Kết quả cập nhật: {row['ket_qua']}\nMã khách hàng: {customer}\n"
                    f"Mã lý do: {row['reason_code'] or 'KHONG'}\nĐịa chỉ mới: {row['dia_chi_moi'] or 'Không'}")
            jobs[m["id"]] = dict(close=None if row["reason_code"] else ticket, email=m["email"],
                                 subject="Re: Cập nhật hồ sơ " + customer, body=body)
        self.jobs, self.answer = jobs, {"khach_hang": results}

    def collect(self, e):
        if e["event"] == "ticket" and re.fullmatch(r"YC-\w+", e["id"]):
            self.tickets[e["customer"]] = (e["id"], e["mst"])
        elif e["event"] == "letter" and re.fullmatch(r"M-\w+", e["id"]) and "@" in e["email"]:
            self.letters[e["id"]] = e
        else:
            raise ValueError("Check ticket or email identifiers")

    def transition(self, e):
        kind, key = e["event"], e.get("id")
        if not self.jobs:
            if kind == "plan":
                self.plan(e["count"])
            else:
                self.collect(e)
            return []
        if self.awaiting:
            if kind != "confirm" or key != self.awaiting:
                raise ValueError("Check last operation first")
            (self.done if key in self.jobs else self.closed).append(key)
            self.awaiting = self.filled = None
            return []
        if kind == "finish" and set(self.done) == set(self.jobs):
            return None
        if kind == "close" and key and key not in self.closed and any(
                job["close"] == key for job in self.jobs.values()):
            actions = [click(e["point"])]
            if "save" in e:
                actions.extend([{"type": "key", "key": "End"}, {"type": "key", "key": "Return"},
                                click(e["save"])])
            self.awaiting = key
            return actions
        job = self.jobs.get(key)
        if not job or key in self.done or (job["close"] and job["close"] not in self.closed):
            raise ValueError("Not an outstanding reply")
        if kind == "fill":
            actions = []
            for point, text in zip(e["fields"], [job["email"], job["subject"], key, job["body"]], strict=True):
                actions.extend([click(point), {"type": "key", "key": "ctrl+a"}, {"type": "type", "text": text}])
            self.filled = key
            return actions
        if kind == "send" and key == self.filled:
            action = click(e["point"])
            self.awaiting = key
            return [action]
        raise ValueError("Check form first")

    def report(self):
        return self.answer
