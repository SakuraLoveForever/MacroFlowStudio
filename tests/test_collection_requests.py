"""Collection requests share the transport but not the season exchange arity."""
import unittest
from macroflow.execution.adventure_protocol import FrameStream, encode_rpc

class CollectionRequestTests(unittest.TestCase):
    def decode(self,name,params):
        value=FrameStream().feed(encode_rpc(name,params))[0]
        self.assertEqual(value['functionName'],name)
        return value['parameters']

    def test_queries_and_activation(self):
        self.assertIsNone(self.decode('getFavoriteBean',[]))
        self.assertEqual(self.decode('activeFavorite',[40001]),[40001])

    def test_compose_three_arguments_does_not_replace_season_two_arguments(self):
        self.assertEqual(self.decode('exchangeStorageItem',[340001,1,'']),[340001,1,''])
        self.assertEqual(self.decode('exchangeStorageItem',[6467,1]),[6467,1])

    def test_collection_extra_argument_is_exact_empty_string(self):
        for params in ([340001,1,'password'],[340001,0,''],[0,1,''],[True,1,'']):
            with self.subTest(params=params),self.assertRaises(ValueError):encode_rpc('exchangeStorageItem',params)
        for params in ([0],[-1],[True]):
            with self.assertRaises(ValueError):encode_rpc('activeFavorite',params)

    def test_collection_and_secondary_verification_replies_route_only_from_master(self):
        from macroflow.execution.adventure_bridge import AdventureBridge
        from types import SimpleNamespace
        from unittest.mock import Mock
        receiver=SimpleNamespace(receive=Mock(),invalidate=Mock())
        bridge=AdventureBridge(receiver,require_unity=False)
        bridge.master_socket='master'
        names=('callbackGetFavoriteBean','callbackActiveFavorite','onExchangeStorageItem','callbackValidateSecPsw')
        for name in names:
            message={'functionName':name,'parameters':[]}
            bridge.observe('other','in',message,2001)
            receiver.receive.assert_not_called()
            bridge.observe('master','in',message,2001)
            receiver.receive.assert_called_once_with(message)
            receiver.receive.reset_mock()
