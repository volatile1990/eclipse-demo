"""storm.select ohne Netz: Die Lautstärke gilt auch, wenn das Preset nicht umschaltet."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))
import storm  # noqa: E402


class FakeSession:
    def __init__(self, preset_answer, volume_answer=True):
        self.lines = ["ssp.preset.[411]"]
        self.sent = []
        self.preset_answer = preset_answer
        self.volume_answer = volume_answer

    def command(self, text, expect=None, seconds=3.0):
        self.sent.append(text)
        if text.startswith("ssp.preset."):
            return self.preset_answer
        if text.startswith("ssp.vol."):
            return text if self.volume_answer else None
        return None


class SelectTest(unittest.TestCase):
    def test_volume_is_set_even_when_the_preset_is_refused(self):
        session = FakeSession(preset_answer="ssp.preset.[411]")
        with self.assertRaises(storm.StormError):
            storm.select(session, preset_id=432, volume=-30.0)
        self.assertEqual(session.sent, ["ssp.preset.[432]", "ssp.vol.[-30.0]"])

    def test_an_unconfirmed_volume_is_an_error(self):
        session = FakeSession(preset_answer="ssp.preset.[432]", volume_answer=False)
        with self.assertRaises(storm.StormError):
            storm.select(session, preset_id=432, volume=-30.0)

    def test_preset_and_volume_confirmed(self):
        session = FakeSession(preset_answer="ssp.preset.[432]")
        self.assertEqual(storm.select(session, preset_id=432, volume=-30.0), 432)

    def test_a_dropped_connection_is_a_storm_error(self):
        class Broken:
            def sendall(self, data):
                raise ConnectionResetError("getrennt")
        session = storm.Session.__new__(storm.Session)
        session.sock, session.buf, session.lines = Broken(), b"", []
        with self.assertRaises(storm.StormError):
            session.command("ssp.vol")


if __name__ == "__main__":
    unittest.main()
