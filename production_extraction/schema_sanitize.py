"""Schema-driven cleanup; original values and stripped keys remain in audit."""
import copy,math,re
from decimal import Decimal,InvalidOperation
from flag_rules import exception_flag
EMPTY={'','na','n/a','none','null','not reported','unknown'}
NUMBER=re.compile(r'^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$')

def sanitize(value,schema,path=()):
    result=copy.deepcopy(value);audit=[]
    types=schema.get('type',[]);types=[types] if isinstance(types,str) else types
    numeric=set(types)&{'number','integer','boolean'}
    if isinstance(value,str) and numeric:
        token=value.strip();new=value;rule=None
        if 'null' in types and token.casefold() in EMPTY:new=None;rule='nullable_scalar_placeholder_to_null'
        elif 'boolean' in types and token.casefold() in {'true','false'}:new=token.casefold()=='true';rule='boolean_string_to_boolean'
        elif set(types)&{'number','integer'} and NUMBER.fullmatch(token):
            try:
                dec=Decimal(token)
                if dec.is_finite() and ('number' in types or dec==dec.to_integral_value()):
                    new=int(dec) if dec==dec.to_integral_value() else float(dec)
                    if isinstance(new,float) and not math.isfinite(new):new=value
                    else:rule='numeric_string_to_number'
            except (InvalidOperation,OverflowError,ValueError) as exc:  # except-class: row_flag
                note={'path':list(path),'original':value,'normalized':value,'rule':'numeric_conversion_failed'}
                exception_flag(note,'R04',exc);audit.append(note)
        if rule:
            result=new;audit.append(dict(path=list(path),original=value,normalized=new,rule=rule))
    elif isinstance(value,dict) and ('object' in types or 'properties' in schema):
        for key,item in value.items():
            if key in schema.get('properties',{}):
                result[key],notes=sanitize(item,schema['properties'][key],path+(key,));audit+=notes
            elif schema.get('additionalProperties') is False and 'properties' in schema:
                del result[key]
                audit.append(dict(path=list(path+(key,)),original=item,normalized=None,rule='strip_undeclared_extra_property'))
    elif isinstance(value,list) and 'items' in schema:
        for i,item in enumerate(value):result[i],notes=sanitize(item,schema['items'],path+(i,));audit+=notes
    return result,audit
