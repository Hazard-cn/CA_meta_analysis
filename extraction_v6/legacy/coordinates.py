"""Printed coordinate conversion and exact local geocoding, standard library only."""
from pathlib import Path
from functools import lru_cache
import csv, hashlib, io, json, math, unicodedata, zipfile
from .flag_rules import emit, config_error
BASE=Path(__file__).resolve().parents[2] / 'production_extraction'

def normalized(value):
    return ''.join(c for c in unicodedata.normalize('NFKD',str(value or '').strip().casefold()) if not unicodedata.combining(c))

def convert_axis(degrees,minutes,seconds,hemisphere,axis):
    if degrees is None:return None,'not_printed'
    values=[v for v in (degrees,minutes,seconds) if v is not None]
    if any(not isinstance(v,(int,float)) or isinstance(v,bool) or not math.isfinite(v) for v in values):return None,'invalid_numeric_part'
    if any(v is not None and (v<0 or v>=60) for v in (minutes,seconds)):return None,'minutes_or_seconds_out_of_range'
    if degrees!=int(degrees) and (minutes is not None or seconds is not None):return None,'fractional_degrees_with_parts'
    allowed=('N','S') if axis=='lat' else ('E','W')
    if hemisphere is not None and hemisphere not in allowed:return None,'invalid_hemisphere'
    if degrees<0 and hemisphere in ('N','E'):return None,'sign_hemisphere_conflict'
    sign=-1 if hemisphere in ('S','W') or hemisphere is None and math.copysign(1,degrees)<0 else 1
    result=sign*(abs(degrees)+(minutes or 0)/60+(seconds or 0)/3600)
    if abs(result)>(90 if axis=='lat' else 180):return None,'coordinate_out_of_range'
    return result,None

def printed_coordinates(metadata):
    lat,le=convert_axis(*(metadata.get('lat_'+p) for p in ('deg','min','sec','hemisphere')),'lat')
    lon,loe=convert_axis(*(metadata.get('lon_'+p) for p in ('deg','min','sec','hemisphere')),'lon')
    errors=[e for e in (le,loe) if e]
    return (lat,lon,[]) if not errors else (None,None,errors)

def ring_contains(point,ring):
    x,y=point; inside=False
    for a,b in zip(ring,ring[1:]+ring[:1]):
        x1,y1=a[:2];x2,y2=b[:2]
        # Natural Earth splits the dateline; normalize any residual crossing locally.
        if abs(x2-x1)>180:
            if x1<0:x1+=360
            else:x2+=360
            px=x+360 if x<0 else x
        else:px=x
        cross=(px-x1)*(y2-y1)-(y-y1)*(x2-x1)
        if abs(cross)<1e-10 and min(x1,x2)<=px<=max(x1,x2) and min(y1,y2)<=y<=max(y1,y2):return True
        if (y1>y)!=(y2>y) and px<(x2-x1)*(y-y1)/(y2-y1)+x1:inside=not inside
    return inside

def polygons(feature):
    geometry=feature['geometry']
    return [geometry['coordinates']] if geometry['type']=='Polygon' else geometry['coordinates'] if geometry['type']=='MultiPolygon' else []

def contains(point,feature):
    return any(ring_contains(point,p[0]) and not any(ring_contains(point,h) for h in p[1:]) for p in polygons(feature))

def segment_km(point,a,b):
    lon,lat=point;scale=math.cos(math.radians(lat))*111.195
    def project(p):return (((p[0]-lon+180)%360-180)*scale,(p[1]-lat)*111.195)
    ax,ay=project(a);bx,by=project(b);dx,dy=bx-ax,by-ay;den=dx*dx+dy*dy
    t=max(0,min(1,-(ax*dx+ay*dy)/den)) if den else 0
    return math.hypot(ax+t*dx,ay+t*dy)

def country_names(feature):
    props=feature.get('properties',{})
    return {normalized(props[k]) for k in ('ADMIN','NAME','NAME_LONG','FORMAL_EN','ISO_A2','ISO_A2_EH','ISO_A3','ADM0_A3','SOVEREIGNT') if props.get(k) and str(props[k])!='-99'}

def land_check(lat,lon,country,features):
    point=(lon,lat);stated=[f for f in features if normalized(country) in country_names(f)]
    if not stated:return dict(passed=False,reason='country_not_resolved',distance_km=None)
    if any(contains(point,f) for f in stated):return dict(passed=True,reason='inside_stated_country',distance_km=0)
    others=[f for f in features if contains(point,f)]
    if others:return dict(passed=False,reason='inside_other_country',distance_km=None,countries=[f.get('properties',{}).get('ADMIN') for f in others])
    # A point inside an interior lake is not offshore and gets no coastal tolerance.
    if any(ring_contains(point,hole) for f in features for p in polygons(f) for hole in p[1:]):
        return dict(passed=False,reason='inland_water',distance_km=None)
    distance=min((segment_km(point,a,b) for f in stated for p in polygons(f) for a,b in zip(p[0],p[0][1:]+p[0][:1])),default=math.inf)
    return dict(passed=distance<=5,reason='coastal_tolerance' if distance<=5 else 'offshore_beyond_tolerance',distance_km=distance if math.isfinite(distance) else None)

@lru_cache(maxsize=1)
def reference_data():
    config=BASE/'config/reference_data.json'
    if not config.exists():return None
    manifest=json.loads(config.read_text('utf8'));files={}
    for item in manifest['files']:
        p=(BASE/item['path']).resolve()
        if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest()!=item['sha256']:config_error('Reference data integrity mismatch: '+str(p))
        files[item['name']]=p
    features=json.loads(files['countries'].read_text('utf8'))['features']
    admin={}
    for line in files['admin1'].read_text('utf8').splitlines():
        fields=line.split('\t')
        if len(fields)>=3:admin[fields[0]]={normalized(v) for v in fields[1:3]}|{normalized(fields[0].split('.',1)[1])}
    index={}
    with zipfile.ZipFile(files['cities500']) as archive:
        with archive.open('cities500.txt') as stream:
            for f in csv.reader(io.TextIOWrapper(stream,encoding='utf8'),delimiter='\t'):
                row=dict(geoname_id=f[0],name=f[1],latitude=float(f[4]),longitude=float(f[5]),country=f[8],admin1=f[10])
                for name in {normalized(f[1]),normalized(f[2])}:
                    index.setdefault(name,[]).append(row)
    return dict(features=features,admin=admin,index=index,manifest=manifest)

def geocode(place,country,admin1,data):
    candidates=data['index'].get(normalized(place),[])
    features=[f for f in data['features'] if normalized(country) in country_names(f)]
    country_codes={normalized(f['properties'].get(k)) for f in features for k in ('ISO_A2','ISO_A2_EH')}
    filtered=[]
    for row in candidates:
        if normalized(row['country']) not in country_codes:continue
        if admin1 and normalized(admin1) not in data['admin'].get(row['country']+'.'+row['admin1'],{normalized(row['admin1'])}):continue
        filtered.append(row)
    unique={r['geoname_id']:r for r in filtered};matches=list(unique.values())
    return (matches[0] if len(matches)==1 else None),matches[:5],len(matches)

def annotate_coordinates(entity,metadata,data=None):
    lat,lon,errors=printed_coordinates(metadata);notes=[]
    entity.update({k:metadata.get(k) for k in COORD_KEYS})
    entity['experiment_notes']={'coordinates_printed':metadata.get('coordinates_printed'),'conversion_errors':errors}
    entity.update(latitude=lat,longitude=lon,coordinate_precision='exact' if lat is not None else None,geocode_candidates=[])
    data=reference_data() if data is None else data
    if lat is None:
        emit(entity,'R10','; '.join(errors))
        if data and metadata.get('place_name_for_geocoding'):
            match,candidates,count=geocode(metadata['place_name_for_geocoding'],metadata.get('country'),metadata.get('admin1'),data)
            entity.update(geocode_candidates=candidates,geocode_match_count=count,geocode_search=metadata['place_name_for_geocoding'],gazetteer='GeoNames cities500')
            if match:
                lat,lon=match['latitude'],match['longitude'];entity.update(latitude=lat,longitude=lon,coordinate_precision='approximate')
            else:emit(entity,'R10','geocode_candidates='+str(count))
    if lat is not None:
        check=land_check(lat,lon,metadata.get('country'),data['features']) if data else dict(passed=False,reason='reference_data_unavailable')
        entity['land_check']=check
        if not check['passed']:emit(entity,'R10',check['reason'])
    if entity['coordinate_precision']=='approximate':emit(entity,'R10','approximate')
    return entity

COORD_KEYS=tuple(axis+'_'+part for axis in ('lat','lon') for part in ('deg','min','sec','hemisphere'))+('coordinates_printed','place_name_for_geocoding','admin1','country')
