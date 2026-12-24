"""Drafts can be written in Dutch; the language is part of the cache key."""

from conftest import events


def test_dutch_drafts_get_their_own_prompt_and_cache(client, auth, report_id, llm):
    def draft():
        return events(client.post(f"/api/reports/{report_id}/disclosures/B3/draft", headers=auth))[-1]

    assert draft()["cached"] is False
    assert "Write the section in English." in llm.calls[-1][1][0].content

    assert client.patch(f"/api/reports/{report_id}", json={"language": "nl"}, headers=auth).json()["language"] == "nl"
    assert draft()["cached"] is False  # not replayed from the English draft
    assert "Write the section in Dutch (Nederlands)." in llm.calls[-1][1][0].content
    assert draft()["cached"] is True and llm.streams == 2

    assert client.patch(f"/api/reports/{report_id}", json={"language": "de"}, headers=auth).status_code == 422
