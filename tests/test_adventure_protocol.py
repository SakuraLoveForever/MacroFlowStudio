import unittest
import zlib

from macroflow.execution.adventure_protocol import FrameStream, arguments, encode_rpc


class AdventureProtocolTests(unittest.TestCase):
    def test_scuffle_start_uses_null_parameter_vector_like_servers_logic(self):
        obj = FrameStream().feed(encode_rpc('kingScuffleStartAfk', []))[0]
        self.assertIsNone(obj['parameters'])

    def test_no_argument_callback_accepts_null_or_omitted_parameter_vector(self):
        for message in ({'functionName': 'callbackLeaveRpgTeam', 'parameters': None},
                        {'functionName': 'callbackLeaveRpgTeam'}):
            with self.subTest(message=message):
                self.assertEqual(arguments(message), [])

    def test_invalid_nonempty_parameter_vectors_are_still_rejected(self):
        for params in ('bad', 1, False, {'1': 7}, {'named': 7}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                arguments({'functionName': 'callbackLeaveRpgTeam', 'parameters': params})

    def test_required_callback_parameters_cannot_be_missing(self):
        for name in ('callbackJoinRpgRoom', 'callbackCreateRpgTeam', 'callbackGetClientRpgUserInfo'):
            for params in ({}, {'parameters': None}):
                with self.subTest(name=name, params=params), self.assertRaises(ValueError):
                    arguments({'functionName': name, **params})

    def test_real_empty_room_query_wire_format(self):
        packet = encode_rpc('getRpgRoomList', [])
        self.assertEqual(len(packet), 75)
        obj = FrameStream().feed(packet)[0]
        self.assertEqual(obj['functionName'], 'getRpgRoomList')
        self.assertEqual(list(obj['parameters']), [])

    def test_room_id_is_a_string_and_unknown_requests_are_rejected(self):
        packet = encode_rpc('joinRpgRoom', ['1234567890123', ''])
        obj = FrameStream().feed(packet)[0]
        self.assertEqual(list(obj['parameters']), ['1234567890123', ''])
        for name, args in [('useStoragePack', ['1', 1]), ('joinRpgRoom', [12, '']),
                           ('getUserDataByLogin', []), ('getRpgTeamInfo', []),
                           ('createRpgRoom', [16, '']), ('createRpgRestrictionRoom', [{}, '']),
                           ('joinRpgRoom', ['12', 'secret']), ('startMatch', []),
                           ('createRpgTeam', [True])]:
            with self.subTest(name=name, args=args), self.assertRaises(ValueError):
                encode_rpc(name, args)

    def test_weekly_all_area_search_uses_only_the_verified_mode_and_default_filters(self):
        for mode in (147, 134, 6, 14, 3, 19, 15):
            with self.subTest(mode=mode):
                rpc, = FrameStream().feed(encode_rpc('searchRoomListAllChannel', [mode, 0, 0]))
                self.assertEqual((rpc['functionName'], list(rpc['parameters'])),
                                 ('searchRoomListAllChannel', [mode, 0, 0]))
        for values in ([1060, 0, 0], [3, 1, 0], [3, 0, 1], [3, 0]):
            with self.subTest(values=values), self.assertRaises(ValueError):
                encode_rpc('searchRoomListAllChannel', values)

    def test_room_status_refresh_uses_canonical_pipe_delimited_room_ids(self):
        ids = '302090819731457|302090819731458'
        rpc, = FrameStream().feed(encode_rpc('refreshRoomStatus', [ids]))
        self.assertEqual((rpc['functionName'], list(rpc['parameters'])), ('refreshRoomStatus', [ids]))
        for value in ('', '0', '01', '1|1', '1||2', '1|', '１', ' 1', '1,2', str(2**53)):
            with self.subTest(value=value), self.assertRaises(ValueError):
                encode_rpc('refreshRoomStatus', [value])

    def test_weekly_self_identity_wire_only_accepts_the_verified_rank(self):
        name = 'getReducedRankOverviewInfo'
        rpc, = FrameStream().feed(encode_rpc(name, [2043001]))
        self.assertEqual((rpc['functionName'], list(rpc['parameters'])), (name, [2043001]))
        for values in ([], [2043002], ['2043001']):
            with self.subTest(values=values), self.assertRaises(ValueError):
                encode_rpc(name, values)

    def test_fragmented_compressed_and_coalesced_frames(self):
        packet = encode_rpc('getRpgRoomList', [])
        body = zlib.compress(packet[5:])
        compressed = (len(body) + 1).to_bytes(4, 'big') + b'\1' + body
        stream = FrameStream()
        self.assertEqual(stream.feed(compressed[:8]), [])
        self.assertEqual(len(stream.feed(compressed[8:] + packet)), 2)
        with self.assertRaises(ValueError):
            stream.feed(b'\0\0\0\0\0')

    def test_attach_mid_frame_can_resynchronize(self):
        stream = FrameStream()
        self.assertEqual(len(stream.feed(b'broken bytes' + encode_rpc('getRpgRoomList', []))), 1)

    def test_false_incomplete_header_during_attachment_does_not_hide_real_frame(self):
        stream = FrameStream()
        self.assertEqual(len(stream.feed(b'\0\0\xff\xff\0\x0a' + encode_rpc('getRpgRoomList', []))), 1)

    def test_unaligned_scan_keeps_a_split_header_after_unrelated_bytes(self):
        packet = encode_rpc('getRpgRoomList', [])
        for split in range(1, 5):
            with self.subTest(split=split):
                stream = FrameStream()
                self.assertEqual(stream.feed(b'\xa5' * 256 + packet[:split]), [])
                [message] = stream.feed(packet[split:])
                self.assertEqual(message['functionName'], 'getRpgRoomList')

    def test_raw_channel_allocation_cannot_bypass_local_adventure_initialization(self):
        for params in (['rpg', None], ['pvp', None], ['rpg', 'other-channel'], ['rpg', ''], ['rpg', 1]):
            with self.subTest(params=params), self.assertRaises(ValueError):
                encode_rpc('getGameChannelServerInfo', params)

    def test_reward_requests_match_the_client_bytecode(self):
        # ServersLogic.getRpgAdventureEvent / claimMonthlyCardPack: callRemote(name, []);
        # fetchRpgAdventureReward(int): gainForFree uses choice type 1.
        for name in ('getRpgAdventureEvent', 'claimMonthlyCardPack'):
            obj = FrameStream().feed(encode_rpc(name, []))[0]
            self.assertEqual((obj['functionName'], list(obj['parameters'])), (name, []))
        obj = FrameStream().feed(encode_rpc('fetchRpgAdventureReward', [1]))[0]
        self.assertEqual(list(obj['parameters']), [1])
        for params in ([None], ['1'], [0], [2], [-2**28 - 1], [2**29]):
            with self.subTest(params=params), self.assertRaises(ValueError):
                encode_rpc('fetchRpgAdventureReward', params)
        for name, params in (('claimMonthlyCardPack', [1]), ('useStoragePack', ['1', 1])):
            with self.subTest(name=name), self.assertRaises(ValueError):
                encode_rpc(name, params)

    def test_team_leave_is_a_separate_empty_rpc_not_a_battle_exit_command(self):
        obj = FrameStream().feed(encode_rpc('leaveRpgTeam', []))[0]
        self.assertEqual(obj['functionName'], 'leaveRpgTeam')
        self.assertEqual(list(obj['parameters']), [])
        with self.assertRaises(ValueError):
            encode_rpc('return_to_lobby', [])


    def test_season_benefit_requests_keep_the_client_parameter_order(self):
        bean = FrameStream().feed(encode_rpc('getFestivalVipBean', [83001]))[0]
        self.assertEqual(bean['functionName'], 'getFestivalVipBean')
        self.assertEqual(bean['parameters'], [83001])
        draw = FrameStream().feed(encode_rpc('exchangeStorageItem', [16600, 1]))[0]
        self.assertEqual(draw['functionName'], 'exchangeStorageItem')
        self.assertEqual(draw['parameters'], [16600, 1])
        star = FrameStream().feed(encode_rpc('drawStarPray', [83001, 3, 1]))[0]
        self.assertEqual(star['parameters'], [83001, 3, 1])

    def test_season_benefit_requests_reject_invalid_identifiers(self):
        for name, params in (('getFestivalVipBean', [0]), ('exchangeStorageItem', [0, 1]),
                             ('exchangeStorageItem', [16600, 0]), ('drawStarPray', [83001, 0, 1]),
                             ('drawStarPray', [83001, 1, 5]), ('getStarPrayData', [0])):
            with self.subTest(name=name, params=params), self.assertRaises(ValueError):
                encode_rpc(name, params)


if __name__ == '__main__':
    unittest.main()
