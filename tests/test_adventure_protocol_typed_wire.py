"""Synthetic named-AMF graph contracts, not accepted live-session responses.

Bodies frozen from protocol-stream-baseline typed-generation1: original PyAMF
encoder with three plain registered data classes in a generator-only process.
Decoder tests never register aliases, encode objects or read temporary fixtures.
"""
import unittest
import zlib


ALIASES = ('common.net.APC', 'lobby.model.rpg.remote.RpgTeamInfo',
           'lobby.model.rpg.remote.RpgUserInfo')

# Raw AMF body SHA-256: 50bb3bdb06347b4f1d81a94f543323c4d9b9314e5e3c785fc51c2b5f28a412d6
TEAM_REPLY_AMF = bytes.fromhex(
    '0a0b1d636f6d6d6f6e2e6e65742e4150431966756e6374696f6e4e616d65062b63616c6c6261636b4372656174655270'
    '675465616d15706172616d657465727309050104010a0b456c6f6262792e6d6f64656c2e7270672e72656d6f74652e52'
    '70675465616d496e666f0b6f776e65720a0b456c6f6262792e6d6f64656c2e7270672e72656d6f74652e527067557365'
    '72496e666f0775696404370967436964054285d62bade03800010d7465616d4964060531302772706747616d65446966'
    '666963756c747949640410156d756c7469706c65496404020101'
)

# Raw AMF body SHA-256: 75e770b873ae14b35e31dfa0a601ff857c576d577f8b1f7f493a203e0f00f547
SHARED_OWNER_AMF = bytes.fromhex(
    '0a0b1d636f6d6d6f6e2e6e65742e4150431966756e6374696f6e4e616d65062b63616c6c6261636b4372656174655270'
    '675465616d15706172616d65746572730909010a0b456c6f6262792e6d6f64656c2e7270672e72656d6f74652e527067'
    '5465616d496e666f0b6f776e65720a0b456c6f6262792e6d6f64656c2e7270672e72656d6f74652e5270675573657249'
    '6e666f0775696404370967436964054285d62bade03800010d7465616d4964060531302772706747616d654469666669'
    '63756c747949640410156d756c7469706c6549640402010a060a060a090e043710054285d62bade038000101'
)

# Raw AMF body SHA-256: 95669da14500ba422b4637542d8a786d798a1f0ef9d60a481db5a9a90e365a16
MIXED_ARRAY_AMF = bytes.fromhex(
    '0a0b1d636f6d6d6f6e2e6e65742e4150431966756e6374696f6e4e616d65062b63616c6c6261636b4372656174655270'
    '675465616d15706172616d657465727309070109050b6e616d65640a0b456c6f6262792e6d6f64656c2e7270672e7265'
    '6d6f74652e52706755736572496e666f0775696404370967436964054285d62bade03800010106097a65726f0a060a06'
    '0a0b456c6f6262792e6d6f64656c2e7270672e72656d6f74652e5270675465616d496e666f0b6f776e65720a060d7465'
    '616d4964060531302772706747616d65446966666963756c747949640410156d756c7469706c65496404020101'
)

# Raw AMF body SHA-256: 98cd2563c0841c428bcfa6d21da5529081c987a83ed106ff8e0949f1dbeec231
CYCLE_AMF = bytes.fromhex(
    '0a0b1d636f6d6d6f6e2e6e65742e4150431966756e6374696f6e4e616d65062b63616c6c6261636b4372656174655270'
    '675465616d15706172616d657465727309050104010a0b456c6f6262792e6d6f64656c2e7270672e72656d6f74652e52'
    '70675465616d496e666f0b6f776e65720a0b456c6f6262792e6d6f64656c2e7270672e72656d6f74652e527067557365'
    '72496e666f0775696404370967436964054285d62bade038000973656c660a06010d7465616d49640605313027727067'
    '47616d65446966666963756c747949640410156d756c7469706c65496404020101'
)


class AdventureProtocolTypedWireTests(unittest.TestCase):
    def _decode(self, body, flag, pyamf):
        from macroflow.execution.adventure_protocol import FrameStream

        for alias in ALIASES:
            self.assertNotIn(alias, pyamf.CLASS_CACHE)
        payload = zlib.compress(body) if flag else body
        frame = (len(payload) + 1).to_bytes(4, 'big') + bytes([flag]) + payload
        stream = FrameStream()
        try:
            messages = stream.feed(frame)
        finally:
            for alias in ALIASES:
                self.assertNotIn(alias, pyamf.CLASS_CACHE)
        self.assertEqual(len(messages), 1)
        self.assertEqual(stream.buffer, bytearray())
        self.assertTrue(stream.aligned)
        root = messages[0]
        self.assertIs(type(root), pyamf.TypedObject)
        self.assertEqual(root.alias, ALIASES[0])
        self.assertEqual(root['functionName'], 'callbackCreateRpgTeam')
        self.assertIs(type(root['parameters']), list)
        return root['parameters']

    def _assert_owner(self, owner, pyamf):
        self.assertIs(type(owner), pyamf.TypedObject)
        self.assertEqual(owner.alias, ALIASES[2])
        self.assertIs(type(owner['uid']), int)
        self.assertEqual(owner['uid'], 55)
        self.assertIs(type(owner['gCid']), float)
        self.assertEqual(owner['gCid'], 3001200000007.0)

    def _assert_team(self, team, pyamf):
        self.assertIs(type(team), pyamf.TypedObject)
        self.assertEqual(team.alias, ALIASES[1])
        self.assertIs(type(team['teamId']), str)
        self.assertEqual(team['teamId'], '10')
        self.assertIs(type(team['rpgGameDifficultyId']), int)
        self.assertEqual(team['rpgGameDifficultyId'], 16)
        self.assertIs(type(team['multipleId']), int)
        self.assertEqual(team['multipleId'], 2)
        self._assert_owner(team['owner'], pyamf)

    def test_named_team_reply_preserves_aliases_and_scalar_types(self):
        import pyamf

        for flag in (0, 1):
            with self.subTest(flag=flag):
                params = self._decode(TEAM_REPLY_AMF, flag, pyamf)
                self.assertEqual(len(params), 2)
                self.assertIs(type(params[0]), int)
                self.assertEqual(params[0], 1)
                self._assert_team(params[1], pyamf)

    def test_shared_owner_preserves_identity_not_just_equality(self):
        import pyamf

        for flag in (0, 1):
            with self.subTest(flag=flag):
                params = self._decode(SHARED_OWNER_AMF, flag, pyamf)
                self.assertEqual(len(params), 4)
                team, owner, again, equal = params
                self._assert_team(team, pyamf)
                self._assert_owner(owner, pyamf)
                self._assert_owner(equal, pyamf)
                self.assertIs(team['owner'], owner)
                self.assertIs(owner, again)
                self.assertEqual(owner, equal)
                self.assertIsNot(owner, equal)

    def test_mixed_array_preserves_key_types_and_owner_references(self):
        import pyamf

        for flag in (0, 1):
            with self.subTest(flag=flag):
                params = self._decode(MIXED_ARRAY_AMF, flag, pyamf)
                self.assertEqual(len(params), 3)
                mixed, owner, team = params
                self._assert_team(team, pyamf)
                self._assert_owner(owner, pyamf)
                self.assertIs(type(mixed), pyamf.MixedArray)
                self.assertEqual(list(mixed), ['named', 0, 1])
                self.assertEqual([type(key) for key in mixed], [str, int, int])
                self.assertIs(type(mixed[0]), str)
                self.assertEqual(mixed[0], 'zero')
                self.assertIs(mixed['named'], owner)
                self.assertIs(mixed[1], owner)
                self.assertIs(team['owner'], owner)

    def test_cycle_preserves_owner_self_reference(self):
        import pyamf

        for flag in (0, 1):
            with self.subTest(flag=flag):
                params = self._decode(CYCLE_AMF, flag, pyamf)
                self.assertEqual(len(params), 2)
                self.assertIs(type(params[0]), int)
                self.assertEqual(params[0], 1)
                team = params[1]
                self._assert_team(team, pyamf)
                self.assertIs(team['owner']['self'], team['owner'])


if __name__ == '__main__':
    unittest.main()
