"""Native collection catalog and deterministic material planning, no game calls."""
import copy
import unittest
from macroflow.execution.collection_catalog import CollectionCatalog, stock_amounts

def tables():
    favorites={str(i):dict(id=i,name=f'藏品{i}',classification=11 if i<10 else 1,catalogId=201 if i<3 else 202 if i<10 else 1801,order=i,type=3,tid=100+i,abilityId=i,**({'syntheticLine':i} if i!=10 else {})) for i in (1,2,3,10)}
    recipes={str(i):dict(id=300000+i,favoriteLine=i,packId=i,packType=22,type=305,favoriteRate='100%',startTime='2017-01-01 00:00:00',endTime='2121-01-01 00:00:00',inputItems=[dict(type=3,tid=900 if i<3 else 101,amount=5)]) for i in (1,2,3)}
    return dict(rpg_favorite=favorites,rpg_favorite_ability={str(i):dict(id=i,tid=100+i,num=2 if i==10 else 1) for i in (1,2,3,10)},storage_exchange=recipes,shop_compositePackItem={str(i):dict(id=i,packId=i,type=3,tid=100+i,num=1,resultType=1,rate=100000) for i in (1,2,3)},rpg_favorite_classification={'1':dict(id=1,name='首领部件',order=1),'11':dict(id=11,name='关卡凭证',order=11)},rpg_favorite_catalog={'1':dict(id=1,name='全部',order=1),'2':dict(id=2,name='工业区',order=2,parentDirectory=1),'201':dict(id=201,name='专家',order=1,parentDirectory=2),'202':dict(id=202,name='猎手',order=2,parentDirectory=2),'1801':dict(id=1801,name='首领目录',order=1,parentDirectory=1)})

class CollectionCatalogTests(unittest.TestCase):
    def test_original_classification_directory_and_existing_activation(self):
        c=CollectionCatalog(tables())
        self.assertEqual([x['name'] for x in c.classifications],['首领部件','关卡凭证'])
        self.assertEqual([x['id'] for x in c.select(classification=11,directory=2)],[1,2,3])
        a=c.next_action(set(),{(3,110):2},now=1800000000)
        self.assertEqual((a['kind'],a['favorite']['id']),('activate',10))
        self.assertEqual(a['inputs'],[(3,110,2)])

    def test_voucher_shared_root_finishes_tier_before_spending_lower_proof(self):
        c=CollectionCatalog(tables())
        a=c.next_action({1},{(3,101):100,(3,900):100},now=1800000000,classification=11)
        self.assertEqual((a['kind'],a['favorite']['id']),('compose',2))
        a=c.next_action({1,2},{(3,101):5},now=1800000000,classification=11)
        self.assertEqual((a['kind'],a['favorite']['id']),('compose',3))
        self.assertEqual(c.next_action({2},{(3,101):5},now=1800000000,classification=11)['favorite']['id'],1)

    def test_multi_material_compose_and_type_are_respected(self):
        t=tables();t['storage_exchange']['1']['inputItems'].append(dict(type=4,tid=901,amount=2));c=CollectionCatalog(t)
        self.assertEqual(c.next_action(set(),{(3,900):5,(3,901):2},now=1800000000,classification=11,directory=201)['favorite']['id'],2)
        a=c.next_action(set(),{(3,900):5,(4,901):2},now=1800000000,classification=11,directory=201)
        self.assertEqual(a['inputs'],[(3,900,5),(4,901,2)])

    def test_expired_recipe_and_random_exchange_are_not_automatic_compose(self):
        t=tables();t['storage_exchange']['1']['endTime']='2017-01-02 00:00:00';c=CollectionCatalog(t)
        a=c.next_action(set(),{(3,900):10},now=1800000000,classification=11)
        self.assertEqual(a['favorite']['id'],2)
        t=tables();t['storage_exchange']['1']['favoriteRate']='50%'
        with self.assertRaises(ValueError):CollectionCatalog(t)

    def test_noop_drop_only_recipe_does_not_consume(self):
        t=tables();t['storage_exchange']['1']['inputItems']=[dict(type=3,tid=101,amount=1)];c=CollectionCatalog(t)
        a=c.next_action(set(),{(3,900):5},now=1800000000,classification=11)
        self.assertEqual(a['favorite']['id'],2)

    def test_input_tables_unchanged(self):
        t=tables();before=copy.deepcopy(t);CollectionCatalog(t)
        self.assertEqual(t,before)

    def test_temporary_activity_rows_do_not_enter_permanent_totals_or_plans(self):
        t=tables();t['rpg_favorite']['99']=dict(id=99,isTemp=48)
        c=CollectionCatalog(t);self.assertEqual(len(c.favorites),4);self.assertNotIn(99,c.by_id)

    def test_owned_weapon_and_separate_ability_fragment_are_both_required(self):
        t=tables();t['rpg_favorite']['10']['type']=1;t['rpg_favorite_ability']['10']['tid']=999
        c=CollectionCatalog(t)
        self.assertIsNone(c.next_action(set(),{(1,110):1},now=1800000000,classification=1))
        self.assertIsNone(c.next_action(set(),{(3,999):2},now=1800000000,classification=1))
        a=c.next_action(set(),{(1,110):1,(3,999):2},now=1800000000,classification=1)
        self.assertEqual((a['kind'],a['inputs']),('activate',[(3,999,2)]))

    def test_expiry_uses_real_millisecond_unit_and_preserves_valid_temporary_stock(self):
        rows=[dict(type=3,tid=900,amount=5,expiredTime=1800000000001),
              dict(type=3,tid=900,amount=7,expiredTime=1799999999999),
              dict(type=3,tid=901,amount=3,expiredTime=0)]
        self.assertEqual(stock_amounts(rows,now=1800000000),{(3,900):5,(3,901):3})


class CollectionDirectoryPathTests(unittest.TestCase):
    def test_native_parent_chain_includes_all_levels_except_all_root(self):
        data=tables()
        data['rpg_favorite_catalog']['2001']=dict(id=2001,name='深层目录',order=1,parentDirectory=201)
        data['rpg_favorite']['1']['catalogId']=2001
        catalog=CollectionCatalog(data)
        self.assertEqual(catalog.directory_path(1),'工业区 / 专家 / 深层目录')
        self.assertEqual(catalog.directory_path(10),'首领目录')
        self.assertEqual(catalog.by_id[1]['directory_path'], '工业区 / 专家 / 深层目录')
        self.assertEqual(catalog.by_id[10]['directory_path'], '首领目录')


class CollectionDirectoryIndexTests(unittest.TestCase):
    def test_repeated_directory_selection_does_not_rescan_all_favorites(self):
        class CountedRows(list):
            visits = 0
            def __iter__(self):
                for row in super().__iter__():
                    self.visits += 1
                    yield row
        catalog = CollectionCatalog(tables())
        catalog.favorites = CountedRows(catalog.favorites)
        for _ in range(5):
            self.assertEqual([row['id'] for row in catalog.select(directory=201)], [1, 2])
            self.assertEqual([row['id'] for row in catalog.select(directory=1801)], [10])
        self.assertEqual(catalog.favorites.visits, 0)

    def test_ancestor_classification_order_and_returned_list_are_preserved(self):
        data = tables()
        data['rpg_favorite_catalog']['2001'] = dict(id=2001, name='深层', order=1, parentDirectory=201)
        data['rpg_favorite_catalog']['999'] = dict(id=999, name='空目录', order=5, parentDirectory=1)
        data['rpg_favorite']['1']['catalogId'] = 2001
        catalog = CollectionCatalog(data)
        for directory, classification, expected in ((0, 0, [10, 2, 3, 1]), (1, 0, [10, 2, 3, 1]),
                (2, 11, [2, 3, 1]), (201, 0, [2, 1]), (2001, 11, [1]), (2, 1, []), (999, 0, [])):
            with self.subTest(directory=directory, classification=classification):
                selected = catalog.select(directory=directory, classification=classification)
                self.assertEqual([row['id'] for row in selected], expected)
                selected.clear()
                self.assertEqual([row['id'] for row in catalog.select(directory=directory,
                                 classification=classification)], expected)
        for options in (dict(directory=998), dict(classification=998)):
            with self.assertRaises(ValueError):
                catalog.select(**options)

    def test_new_catalog_owns_new_directory_membership(self):
        original = CollectionCatalog(tables())
        data = tables()
        data['rpg_favorite']['1']['catalogId'] = 1801
        newer = CollectionCatalog(data)
        self.assertEqual([row['id'] for row in original.select(directory=201)], [1, 2])
        self.assertEqual([row['id'] for row in newer.select(directory=201)], [2])
        self.assertEqual([row['id'] for row in newer.select(directory=1801)], [10, 1])
