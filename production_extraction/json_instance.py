"""Strict schema decoding with at most one uniquely proven missing close token."""
import json,re
import jsonschema
from schema_sanitize import sanitize


def decode_instance(text,schema,sanitize_input=False):
    # Strict legacy decoder remains independently testable. Every production
    # text call explicitly enables the schema-driven representation boundary.
    def clean(value):return sanitize(value,schema) if sanitize_input else (value,[])
    try:
        value,notes=clean(json.loads(text));jsonschema.validate(value,schema)
        return value,dict(rule='schema_driven_representation_cleanup',sanitized_fields=notes) if notes else None
    except json.JSONDecodeError as error:  # except-class: reraise
        # A missing structural close before the next key can be repaired without
        # changing a quoted string, number, sign, decimal or data value. Accept
        # only ONE candidate that parses AND satisfies the complete schema.
        in_string=False;escape=False;outside=set()
        for i,char in enumerate(text):
            if not in_string:outside.add(i)
            if escape:escape=False
            elif char=='\\' and in_string:escape=True
            elif char=='"':in_string=not in_string
        matches=[]
        for offset in range(max(0,error.pos-120),min(len(text),error.pos)+1):
            if offset not in outside or text[offset:offset+1] not in (',','}',']'):continue
            for token in (']','}'):
                candidate=text[:offset]+token+text[offset:]
                try:
                    value,notes=clean(json.loads(candidate));jsonschema.validate(value,schema)
                    matches.append((value,dict(rule='unique_schema_valid_single_missing_close_token',offset=offset,inserted_token=token,data_tokens_changed=False,sanitized_fields=notes)))
                except (ValueError,jsonschema.ValidationError):continue  # except-class: probe
        if len(matches)!=1:raise error
        return matches[0]
