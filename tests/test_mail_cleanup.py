from email.header import Header

from app.services import mail_cleanup as mc


class FakeConn:
    def __init__(self, subjects):
        self.subjects = subjects
        self.stored = []
        self.selected = []
        self.query = None

    def select(self, box, readonly=False):
        self.selected.append((box, readonly))
        return "OK", [b""]

    def search(self, charset, *criteria):
        self.query = criteria
        return "OK", [b" ".join(str(i + 1).encode() for i in range(len(self.subjects)))]

    def fetch(self, num, spec):
        s = self.subjects[int(num) - 1]
        raw = ("Subject: " + Header(s, "utf-8").encode() + "\r\n\r\n").encode()
        return "OK", [(b"1 (BODY[HEADER.FIELDS (SUBJECT)] {0}".replace(b"{0}", b"{n}"), raw), b")"]

    def store(self, num, op, flag):
        self.stored.append((num, op, flag))
        return "OK", []


SUBJECTS = ["【FPG 12/01】3 案公告 08:10（1/1）", "【PCC 12/02】2 案公告 08:12", "私人信件", "Re: 【FPG 話題"]


def test_only_digest_subjects_match():
    conn = FakeConn(SUBJECTS)
    nums = mc.find_old_digests(conn, days=90, recipient="a@example.com")
    assert nums == [b"1", b"2"]
    assert conn.selected[0][1] is True  # 搜尋時唯讀
    assert "in:sent older_than:90d to:a@example.com" in conn.query[1]


def test_trash_labels_each_message():
    conn = FakeConn(SUBJECTS)
    mc.trash(conn, [b"1", b"2"])
    assert conn.stored == [(b"1", "+X-GM-LABELS", "\\Trash"), (b"2", "+X-GM-LABELS", "\\Trash")]


def test_decode_multiline_subject():
    assert mc.decode_subject(b"Subject: =?utf-8?B?44CQRlBH?=\r\n =?utf-8?B?44CR?=\r\n") .startswith("【FPG")
