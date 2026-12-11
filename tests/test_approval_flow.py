"""The follow-up date change is saved only after explicit approval."""

from __future__ import annotations


def _date(client, rid):
    return client.get(f"/api/records/{rid}").json()["next_follow_up_date"]


def test_propose_then_approve_saves_change(client):
    assert _date(client, "D-1002") == "2026-11-27"
    r = client.post("/api/proposals", json={"record_id": "D-1002", "new_date": "2026-12-15"})
    assert r.status_code == 201
    p = r.json()
    assert (p["record_id"], p["old_follow_up_date"], p["new_follow_up_date"], p["status"]) == \
        ("D-1002", "2026-11-27", "2026-12-15", "pending")
    assert _date(client, "D-1002") == "2026-11-27"  # proposing alone changes nothing

    r = client.post(f"/api/proposals/{p['proposal_id']}/approve")
    assert r.status_code == 200
    assert r.json()["record"]["next_follow_up_date"] == "2026-12-15"
    assert r.json()["record"]["follow_up_status"] == "upcoming"
    assert _date(client, "D-1002") == "2026-12-15"
    assert [a["event"] for a in client.get("/api/audit").json()] == ["proposed", "approved"]

    # a decided proposal cannot be approved again
    assert client.post(f"/api/proposals/{p['proposal_id']}/approve").status_code == 409


def test_reject_leaves_record_unchanged(client):
    p = client.post("/api/proposals", json={"record_id": "D-1020", "new_date": "2026-12-20"}).json()
    r = client.post(f"/api/proposals/{p['proposal_id']}/reject")
    assert r.status_code == 200 and r.json()["proposal"]["status"] == "rejected"
    assert _date(client, "D-1020") == "2026-11-28"
    # rejected proposal cannot be approved afterwards
    assert client.post(f"/api/proposals/{p['proposal_id']}/approve").status_code == 409
    assert _date(client, "D-1020") == "2026-11-28"


def test_abandoned_proposal_leaves_record_unchanged(client):
    client.post("/api/proposals", json={"record_id": "D-1004", "new_date": "2026-12-19"})
    # user asks something else and never approves
    client.post("/api/ask", json={"question": "Which open follow-ups are overdue?"})
    assert _date(client, "D-1004") == "2026-12-01"
    assert [p["status"] for p in client.get("/api/proposals").json()] == ["pending"]


def test_stale_proposal_is_not_applied(client):
    a = client.post("/api/proposals", json={"record_id": "D-1005", "new_date": "2026-12-12"}).json()
    b = client.post("/api/proposals", json={"record_id": "D-1005", "new_date": "2026-12-20"}).json()
    assert client.post(f"/api/proposals/{a['proposal_id']}/approve").status_code == 200
    r = client.post(f"/api/proposals/{b['proposal_id']}/approve")
    assert r.status_code == 409 and "stale" in r.json()["detail"]
    assert _date(client, "D-1005") == "2026-12-12"


def test_invalid_proposals_are_refused(client):
    assert client.post("/api/proposals", json={"record_id": "D-9999", "new_date": "2026-12-15"}).status_code == 404
    assert client.post("/api/proposals", json={"record_id": "D-1002", "new_date": "15/12/2026"}).status_code == 400
    assert client.post("/api/proposals", json={"record_id": "D-1002", "new_date": "2026-02-30"}).status_code == 400
    assert client.post("/api/proposals", json={"record_id": "D-1002", "new_date": "2026-11-27"}).status_code == 400
    assert client.post("/api/proposals/P-nope/approve").status_code == 404


def test_proposal_warnings_for_closed_or_past_dates(client):
    p = client.post("/api/proposals", json={"record_id": "D-1003", "new_date": "2026-12-01"}).json()
    text = " ".join(p["warnings"])
    assert "closed" in text and "still be overdue" in text


def test_chat_request_creates_pending_proposal_only(client):
    res = client.post("/api/ask", json={"question": "Move the follow-up for D-1002 to 15 December 2026"}).json()
    assert len(res["proposals"]) == 1
    p = res["proposals"][0]
    assert (p["record_id"], p["old_follow_up_date"], p["new_follow_up_date"]) == ("D-1002", "2026-11-27", "2026-12-15")
    assert "Nothing has been saved" in res["answer"]
    assert _date(client, "D-1002") == "2026-11-27"
    client.post(f"/api/proposals/{p['proposal_id']}/approve")
    assert _date(client, "D-1002") == "2026-12-15"


def test_reset_restores_csv(client):
    p = client.post("/api/proposals", json={"record_id": "D-1002", "new_date": "2026-12-15"}).json()
    client.post(f"/api/proposals/{p['proposal_id']}/approve")
    client.post("/api/reset")
    assert _date(client, "D-1002") == "2026-11-27"
    assert client.get("/api/audit").json() == []
