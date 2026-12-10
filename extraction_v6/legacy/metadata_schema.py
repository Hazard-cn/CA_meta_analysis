from .contracts import obj, arr, N, I, PROV
STRING={'type':['string','null']}
def choice(*values):return {'enum':list(values)+[None]}
def strings(*names):return {k:STRING for k in names}
def nullable_array(item):return {'type':['array','null'],'items':item}
YES=choice('yes','no','unclear')
COORD_FIELDS={**{axis+'_'+part:N for axis in ('lat','lon') for part in ('deg','min','sec')},
              'lat_hemisphere':choice('N','S'),'lon_hemisphere':choice('E','W'),
              **strings('coordinates_printed','place_name_for_geocoding','admin1','country')}
ARM_FIELDS={
    'tillage_category':choice('NT','RT','CT','other','unclear'),
    **strings('tillage_implement','n_fertilizer_reported','organic_amendment_type','crop_establishment_method'),
    **{k:N for k in ('tillage_depth_cm','tillage_passes_yr','residue_retained_pct','residue_cover_pct','residue_amount_mg_ha','cycle_length_years','organic_amendment_mg_ha')},
    'soil_inversion':choice('yes','no','partial','unclear'),
    'residue_management':choice('retained_surface','incorporated','stubble_only','removed','burned','grazed','mixed','none','not_reported','unclear'),
    'rotation_temporal':YES,'cover_crop_present':YES,'intercrop_present':YES,'mineral_pk_applied':YES,
    'crop_sequence':nullable_array(STRING),
    'n_by_crop':nullable_array(obj({'crop':STRING,'kg_n_ha':N})),
    'weed_control_method':choice('mechanical','herbicide','mixed','none','not_reported')}
COMPARISON_FIELDS={'cointerventions_balanced':choice('yes','no','partly','unclear'),
                   'other_differences':nullable_array({'type':'string','enum':['cultivar','sowing_date','density','crop','other']})}
SOC_FIELDS={
    'soc_metric_type':choice('concentration','stock','change','rate','relative_index'),
    'carbon_pool':choice('bulk_soil','aggregate_fraction','particle_size_fraction','labile_fraction'),
    'carbon_form':choice('organic_c','total_c_carbonate_free','total_c_calcareous_or_unknown','som'),
    'analysis_method':choice('dry_combustion','wet_oxidation','wet_oxidation_corrected','loss_on_ignition','other','not_reported'),
    'stock_method':choice('fixed_depth','esm','not_applicable','not_reported'),
    'bd_basis':choice('arm_specific','common','not_applicable','not_reported')}
GROUPS={'sites':('site_id','site_registry',COORD_FIELDS), 'experiments':('experiment_id','experiments',COORD_FIELDS),
        'arms':('arm_id','treatment_arms',ARM_FIELDS),'comparisons':('comparison_id','comparisons',COMPARISON_FIELDS),
        'soc_metrics':('metric_id','metric_registry',SOC_FIELDS)}
METADATA_SCHEMA=obj({group:arr(obj({idkey: {'type':'string'},**fields,'provenance':PROV})) for group,(idkey,_,fields) in GROUPS.items()})
