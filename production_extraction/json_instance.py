"""Strict schema decoding with at most one uniquely proven missing close token."""
import json,re
import jsonschema


def decode_instance(text,schema):
    try:
        value=json.loads(text);jsonschema.validate(value,schema);return value,None
    except json.JSONDecodeError as error:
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
                    value=json.loads(candidate);jsonschema.validate(value,schema)
                    matches.append((value,dict(rule='unique_schema_valid_single_missing_close_token',offset=offset,inserted_token=token,data_tokens_changed=False)))
                except (ValueError,jsonschema.ValidationError):continue
        if len(matches)!=1:raise error
        return matches[0]
