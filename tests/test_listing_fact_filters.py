"""Declared facts through actual read-only public HTTP/PG queries.

Reuses the owned dimension fixture and its eleven regression cases. No main,
startup, real database, accounts or provider calls; fixture writes precede GETs.
"""
import json
from pathlib import Path
from uuid import UUID

from sqlalchemy import Text, cast, literal, select
from sqlalchemy.orm import Session

from tests import test_listing_dimension_filters as dimensions
from models.listing import Listing
from utils.listing_facts import INVALID_FACTS, construction_column, normalized_construction


VECTORS = json.loads((Path(__file__).parent / "fixtures/property-fact-filters.json").read_text(encoding="utf-8"))


class ListingFactFilterTests(dimensions.ListingDimensionFilterTests):
    @classmethod
    def seed(cls):
        super().seed()
        stages = {1: " Pre Construction ", 2: "UNDER-Construction", 3: "completed", 6: "under construction",
                  7: "off_plan", 8: "COMPLETED", 9: "pre_construction", 10: "under_construction",
                  11: "\ufeffPre\u00a0construction\u3000", 12: " pre-construction ", 13: "pre__construction",
                  14: "unknown", 15: "completed"}
        with Session(cls.engine) as db:
            for row in db.query(Listing).all():
                number = row.id.int
                row.seller_financing = number in {1, 3, 9, 10, 11, 12, 15}
                row.gated_community = number in {1, 2, 6, 9, 10, 11, 12, 15}
                row.tax_exempt = number in {1, 4, 9, 10, 12}
                row.construction_status = stages.get(number)
                if number in {1, 11, 12}:
                    row.features = row.features + ["Oceanfront"]
            db.commit()

    def test_fact_normalization_shared_vectors_are_actual_postgresql(self):
        with Session(self.engine) as db:
            for vector in VECTORS["construction"]:
                with self.subTest(vector=vector), db.begin_nested():
                    column = cast(literal(vector["value"], type_=Text), Text)
                    self.assertEqual(db.scalar(select(construction_column(column))), vector["normalized"])
                    self.assertEqual(normalized_construction(vector["value"]), vector["normalized"])

    def test_listed_only_flags_and_normalized_stages_keep_active_visibility(self):
        cases = [("seller_financing", "listed", {1, 3, 11, 12, 15}),
                 ("gated_community", "listed", {1, 2, 6, 11, 12, 15}),
                 ("tax_exempt", "listed", {1, 4, 12}),
                 ("construction_status", "pre_construction", {1, 11, 12}),
                 ("construction_status", "under_construction", {2, 6}),
                 ("construction_status", "completed", {3, 8, 15})]
        for key, value, expected in cases:
            with self.subTest(key=key, value=value):
                cards = self.get(params=[(key, value)])
                mapped = self.get("/listings/map", [(key, value)])
                self.assertEqual(self.ids(cards), expected)
                self.assertEqual((cards["total"], mapped["total"]), (len(expected), len(expected)))
                self.assertEqual(mapped["mapped_total"] + mapped["unmapped_total"], len(expected))
                self.assertTrue(self.ids(mapped) <= expected)
                self.assertNotIn("PRIVATE-", json.dumps(cards) + json.dumps(mapped))

    def test_fact_pagination_count_median_and_average_share_filtered_base(self):
        params = [("seller_financing", "listed"), ("purpose", "sale"), ("price_currency", "USD"),
                  ("sort", "low"), ("page_size", "2")]
        pages = [self.get(params=params + [("page", str(page))]) for page in (1, 2, 3)]
        self.assertEqual([UUID(row["id"]).int for page in pages for row in page["items"]], [1, 11, 12, 15, 3])
        for page in pages:
            self.assertEqual(page["total"], 5)
            self.assertEqual(page["median_price"], 120000)
            self.assertAlmostEqual(page["avg_roi"], 7.6)
        mapped = self.get("/listings/map", params[:-2] + [("limit", "1")])
        self.assertEqual((mapped["total"], mapped["mapped_total"], mapped["unmapped_total"], mapped["returned"]), (5, 3, 2, 1))
        self.assertTrue(mapped["truncated"])

    def test_facts_compose_with_oceanfront_dimensions_currency_and_spatial(self):
        params = [("seller_financing", "listed"), ("gated_community", "listed"), ("tax_exempt", "listed"),
                  ("construction_status", "pre_construction"), ("purpose", "sale"), ("price_currency", "USD"),
                  ("locations", "Cabarete"), ("features", "Oceanfront"), ("baths", "2.5"),
                  ("min_area", "1000"), ("max_area", "1500"), ("area_unit", "sqft"), ("max_price", "120000")]
        self.assertEqual(self.ids(self.get(params=params)), {1, 12})
        self.assertEqual(self.get("/listings/map", params)["total"], 2)
        for shape in ("radius,19.75,-70.45,4", "polygon,19.74,-70.46,19.74,-70.44,19.76,-70.44,19.76,-70.46"):
            cards = self.get(params=params + [("spatial", shape)])
            mapped = self.get("/listings/map", params + [("spatial", shape)])
            self.assertEqual(self.ids(cards), {1})
            self.assertEqual(self.ids(mapped), {1})
            self.assertEqual((cards["total"], mapped["total"]), (1, 1))
            self.assertEqual(cards["spatial_excluded_unlocated"], 1)
            self.assertEqual(mapped["spatial_excluded_unlocated"], 1)

    def test_unknown_false_or_repeated_facts_fail_generic_before_query(self):
        invalid = [[tuple(pair)] for pair in VECTORS["invalid"]]
        invalid += [[(key, value), (key, value)] for key, value in
                    (("seller_financing", "listed"), ("gated_community", ""),
                     ("tax_exempt", "listed"), ("construction_status", "completed"))]
        for endpoint in ("/listings", "/listings/map"):
            for params in invalid:
                with self.subTest(endpoint=endpoint, params=params):
                    self.assertEqual(self.get(endpoint, params, status=422), {"detail": INVALID_FACTS})
                    self.assertEqual(type(self).db_calls, 0)
                    self.assertEqual(type(self).statements, [])

    def test_omitted_empty_facts_keep_legacy_and_openapi_advertises_exact_values(self):
        blank = [(key, "") for key in ("seller_financing", "gated_community", "tax_exempt", "construction_status")]
        for endpoint in ("/listings", "/listings/map"):
            self.assertEqual(self.get(endpoint, blank), self.get(endpoint))
        document = self.client.get("/openapi.json").json()
        for endpoint in ("/listings", "/listings/map"):
            parameters = {p["name"]: p["schema"] for p in document["paths"][endpoint]["get"]["parameters"]}
            for key in ("seller_financing", "gated_community", "tax_exempt"):
                self.assertEqual(parameters[key]["enum"], ["", "listed"])
            self.assertEqual(parameters["construction_status"]["enum"], ["", "pre_construction", "under_construction", "completed"])
