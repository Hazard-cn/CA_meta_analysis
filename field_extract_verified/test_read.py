import unittest
import fitz
from .read import resolve_key, normalized_inventory, get_groups
from .regions import caption_for


class OriginalPageIdentityTests(unittest.TestCase):
    def test_column_caption_beats_source_order(self):
        box=fitz.Rect(300,550,550,680)
        text=[(40,575,295,606,"Table 2\nLeft column"),(309,514,555,546,"Table 3\nRight column")]
        self.assertEqual(caption_for(box,text)[0],"3")

    def test_ambiguous_table_captions_do_not_bind(self):
        box=fitz.Rect(40,550,550,680)
        text=[(40,513,550,545,"Table 2\nFirst candidate"),(40,514,550,546,"Table 3\nSecond candidate")]
        self.assertIsNone(caption_for(box,text))

    def test_citation_with_delimited_key(self):
        pages = {"main:p3":{}, "main:p31":{}, "12a:p3":{}}
        self.assertEqual(resolve_key("main:p3; main; PDF physical page 3", pages), "main:p3")
        self.assertIsNone(resolve_key("main:p3 or 12a:p3", pages))
        self.assertIsNone(resolve_key("main:p30; main", pages))

    def test_unknown_target_key_is_visible(self):
        with self.assertRaisesRegex(ValueError, "Unresolved original"):
            normalized_inventory(dict(experiments=[], sources=[dict(key="made up", decision="target")]),{})

    def test_different_valid_page_is_not_the_named_source(self):
        row=dict(source_index=1,groups=[dict(page_key="main:p12")])
        with self.assertRaisesRegex(ValueError,"original page"):
            get_groups(dict(sources=[row]),1,"main:p2",{"main:p2":{}})
