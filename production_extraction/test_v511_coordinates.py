import copy, unittest
from coordinates import convert_axis, printed_coordinates, normalized, geocode, land_check, annotate_coordinates

def square(name,code,x1,y1,x2,y2):
    return {'properties':{'ADMIN':name,'ISO_A2':code},'geometry':{'type':'Polygon','coordinates':[[[x1,y1],[x2,y1],[x2,y2],[x1,y2],[x1,y1]]]}}

class Coordinates(unittest.TestCase):
    def test_printed_decimal_dms_and_sign(self):
        for args,expected in [((14,30,0,'N','lat'),14.5),((14.17,None,None,'S','lat'),-14.17),((-14.17,None,None,None,'lat'),-14.17),((-14,30,0,None,'lat'),-14.5),((-14,30,0,'S','lat'),-14.5),((-0.0,30,0,None,'lat'),-.5)]:
            self.assertEqual(convert_axis(*args),(expected,None))
    def test_invalid_parts_do_not_silently_convert(self):
        for args in [(25,89,None,'N','lat'),(25,0,60,'N','lat'),(14.17,1,None,'N','lat'),(-14,None,None,'N','lat'),(91,None,None,None,'lat'),(181,None,None,None,'lon'),(25,-1,None,None,'lat')]:
            value,error=convert_axis(*args);self.assertIsNone(value);self.assertTrue(error)
    def data(self):
        return {'features':[square('Example','EX',0,0,1,1)],'admin':{'EX.01':{'province','01'}},'index':{'city':[dict(geoname_id='1',name='Cíty',latitude=.5,longitude=.5,country='EX',admin1='01')]}}
    def test_exact_geocode_unique_zero_multiple_and_admin(self):
        data=self.data();self.assertEqual(normalized(' Cíty '),'city')
        self.assertEqual(geocode('Cíty','Example','Province',data)[2],1)
        self.assertEqual(geocode('Cityy','Example',None,data)[2],0)
        self.assertEqual(geocode('City','Example','Elsewhere',data)[2],0)
        data['index']['city'].append({**data['index']['city'][0],'geoname_id':'2'})
        match,candidates,count=geocode('city','EX',None,data);self.assertIsNone(match);self.assertEqual(count,2)
    def test_coast_only_tolerance(self):
        features=[square('Example','EX',0,0,1,1)]
        self.assertTrue(land_check(.5,.5,'EX',features)['passed'])
        self.assertTrue(land_check(.5,-3/111.195,'EX',features)['passed'])
        self.assertFalse(land_check(.5,-10/111.195,'EX',features)['passed'])
        features.append(square('Neighbor','NB',1,0,2,1))
        result=land_check(.5,1+3/111.195,'EX',features)
        self.assertFalse(result['passed']);self.assertEqual(result['reason'],'inside_other_country')
    def test_holes_not_coastal_and_multipolygon(self):
        f=square('Example','EX',0,0,2,2);f['geometry']['coordinates'].append([[.9,.9],[1.1,.9],[1.1,1.1],[.9,1.1],[.9,.9]])
        self.assertEqual(land_check(1,1,'EX',[f])['reason'],'inland_water')
        f['geometry']={'type':'MultiPolygon','coordinates':[f['geometry']['coordinates']]}
        self.assertTrue(land_check(.5,.5,'EX',[f])['passed'])
    def test_invalid_printed_preserved_and_approximate_queued(self):
        meta=dict(lat_deg=25,lat_min=89,lon_deg=88,lon_min=76,coordinates_printed='25 89 N, 88 76 E',place_name_for_geocoding='city',country='EX')
        row=annotate_coordinates({},meta,self.data());self.assertEqual(row['coordinate_precision'],'approximate');self.assertIn('R10',row['flag_codes']);self.assertEqual(row['experiment_notes']['coordinates_printed'],meta['coordinates_printed'])
    def test_missing_geocode_never_invents_coordinate(self):
        row=annotate_coordinates({},dict(place_name_for_geocoding='absent',country='EX'),self.data())
        self.assertIsNone(row['latitude']);self.assertIsNone(row['longitude']);self.assertIn('R10',row['flag_codes'])

if __name__=='__main__':unittest.main()
