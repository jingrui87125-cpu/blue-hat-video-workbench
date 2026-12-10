import unittest

from editor import launch_headlines
from red_dyno import measure_pairs, measure_rows, number_anchor
from red_visuals import launch_simulation, trim_visual_flashes
from torqlyn_opening import badge_start
from workbench_layers import caption_text


class RedVisualsTest(unittest.TestCase):
    def test_simulated_launch_skips_two_clutch_flashes(self):
        clutch_in={'description':'4-puck clutch disc', 'anchor':'On launch', 'keep_cut':True}
        demo={'kind':'full','launch_simulation':True}
        recap={'description':'clutch slip recap', 'anchor':'If it slips', 'keep_cut':True}
        clutch_main={'description':'ACT disc', 'anchor':'This TSX uses'}
        rows=[(947,0,clutch_in),(960,1,demo),(1140,2,recap),(1157,3,clutch_main)]
        self.assertEqual(trim_visual_flashes(rows,1233),[(947,1,demo),(1157,3,clutch_main)])

    def test_exact_measurement_retains_its_right_boundary(self):
        prep={'description':'idle shot'}
        result={'exact_reveal_word':'430'}
        rows=[(20,0,prep),(32,1,result)]
        self.assertEqual(trim_visual_flashes(rows,122),rows)

    def test_launch_semantic_heading_and_authored_overrides(self):
        scene={'id':7,'visual':'全屏起步失败，前轮打滑和无数值指针示意', 'titles':['ILLUSTRATION']}
        self.assertTrue(launch_simulation(scene))
        self.assertFalse(launch_simulation({'visual':'a real clean launch with no slipping'}))
        evidence={'kind':'full','launch_simulation':True}
        cue=[(0,0,evidence)]
        generic=[{'start':0,'end':62,'label':'ILLUSTRATION'}]
        self.assertEqual(launch_headlines(generic,cue,scene,200)[0]['label'],'FAILED LAUNCH')
        authored={'start':0,'end':62,'label':'TRACTION LOST'}
        self.assertEqual(launch_headlines([authored],cue,{**scene,'titles':['TRACTION LOST']},200),[authored])
        self.assertEqual(launch_headlines([],cue,{**scene,'headline_mode':'off'},200),[])

    def test_opening_uses_authored_number_time_and_source_question(self):
        words=[{'word':'Acura','start':0.12},{'word':'2,050','start':.97},{'word':'WHP','start':1.1}]
        self.assertEqual(badge_start({},words,value='2050'),30)
        self.assertEqual(badge_start({},words,value='2000'),0)
        self.assertEqual(caption_text('540?',case='source'),'540?')

    def test_dyno_pairs_accept_either_order_without_number_substrings(self):
        self.assertEqual(measure_pairs(['430 WHP @ 10 PSI','15 PSI / 505 WHP','1,200.5 WHP at 20.5 PSI']),
                         (('10','430'),('15','505'),('20.5','1,200.5')))
        self.assertIsNone(number_anchor('430','At 4300 RPM, the torque was 430.5.'))
        self.assertEqual(number_anchor('1200','It made 1,200. Then the runner stopped.'),'1,200')
        scenes=[{'id':11,'titles':['430 WHP / 10 PSI'],'visual':'Dyno 测功卡',
                 'narration':'On the Dyno, the owner reported 430 at ten.'}]
        self.assertEqual(measure_rows({'scenes':scenes})[11][-1],('430',(('10','430'),),1,'solo'))


if __name__=='__main__':
    unittest.main()
