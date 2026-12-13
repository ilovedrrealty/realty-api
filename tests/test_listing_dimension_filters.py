"""Public list/map dimension contracts against owned loopback PostgreSQL.

Router-only application, immutable synthetic inventory, read-only GET sessions.
No main/lifespan, production database, credentials or provider calls.
"""
import json
import os
import re
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

os.environ.update(DATABASE_URL="sqlite+pysqlite:///:memory:", JWT_SECRET="synthetic-dimension-tests-only",
                  GHL_ENABLED="false", GHL_API_KEY="", GHL_LOCATION_ID="", RESEND_API_KEY="",
                  LEAD_DELIVERY_ENABLED="false", CUSTOMER_MESSAGES_ENABLED="false",
                  SUPABASE_URL="", SUPABASE_SERVICE_KEY="", PAYPAL_CLIENT_ID="", PAYPAL_CLIENT_SECRET="")

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from database import Base, get_db
from models.listing import Listing
from models.listing_location_review import ListingLocationReview
from models.user import User
from routes import listings
from utils.listing_dimensions import INVALID_DIMENSIONS


@unittest.skipUnless(os.environ.get("SEARCH_FILTER_TEST_DATABASE_URL"), "Requires disposable loopback PostgreSQL")
class ListingDimensionFilterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(os.environ["SEARCH_FILTER_TEST_DATABASE_URL"])
        if url.get_backend_name() != "postgresql" or url.host not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("Only disposable loopback PostgreSQL is allowed")
        cls.schema = "listing_dimensions_test_" + uuid4().hex
        cls.bootstrap = create_engine(url)
        cls.addClassCleanup(cls.cleanup_owned_schema)
        with cls.bootstrap.begin() as db:
            db.execute(text(f'CREATE SCHEMA "{cls.schema}"'))
        cls.engine = create_engine(url, connect_args={"options": "-csearch_path=" + cls.schema
                                  + " -clock_timeout=5000 -cstatement_timeout=15000"}, pool_size=2)
        Base.metadata.create_all(cls.engine, tables=[User.__table__, Listing.__table__, ListingLocationReview.__table__])
        cls.api_active, cls.db_calls, cls.statements = False, 0, []

        @event.listens_for(cls.engine, "before_cursor_execute")
        def observe_sql(connection, cursor, statement, parameters, context, executemany):
            if cls.api_active:
                cls.statements.append(statement)

        cls.seed()
        cls.original_rows = cls.snapshot()
        app = FastAPI()
        app.include_router(listings.router)

        def owned_db():
            cls.db_calls += 1
            with Session(cls.engine) as db:
                # A mistaken write from any exercised GET fails at PostgreSQL.
                db.execute(text("SET TRANSACTION READ ONLY"))
                yield db

        app.dependency_overrides[get_db] = owned_db
        cls.client = TestClient(app)

    @classmethod
    def seed(cls):
        with Session(cls.engine) as db:
            owner = User(id=uuid4(), email="private-owner@example.invalid", display_name="Synthetic owner",
                         role="admin", email_verified=True, status="active")
            db.add(owner)
            db.flush()
            # number,baths,sqft,price,location,type,purpose,currency,bedrooms,roi,pool
            fixtures = [
                (1,"2.5",1000,100000,"Cabarete","villa","sale","USD",3,8,True),
                (2,"3",1001,200000,"Cabarete","villa","sale","USD",4,10,True),
                (3,"2",999,300000,"Cabarete","condo","sale","USD",2,6,False),
                (4,None,None,400000,"Sosúa","villa","both","USD",None,12,False),
                (5,"0",0,500000,"Sosúa","land","sale","USD",0,0,False),
                (6,"1.5",2000,60,"Cabarete","apartment","rent","USD",3,9,False),
                (7,"99.5",-10,700000,"Sosúa","land","sale","USD",0,7,False),
                (8,"0",500,800000,"Cabarete","villa","sale","USD",1,5,False),
                (9,"4",1200,900000,"Cabarete","villa","sale","USD",3,9,True),
                (10,"2.5",1000,1000000,"Cabarete","villa","sale","USD",3,11,True),
                (11,"2.5",1000,110000,"Playa Dorada","villa","both","USD",3,8,True),
                (12,"3.5",1500,7140000,"Cabarete","villa","sale","DOP",3,8,True),
                (13,"2.5",2000000000,130000,"Santiago","commercial","sale","USD",3,8,False),
                (14,None,1,25,"La Vega","land","rent","USD",0,0,False),
                (15,"99.5",1000,150000,"Cabarete","commercial","sale","USD",3,8,True),
            ]
            points = {1: ("19.75","-70.45"), 2: ("19.751","-70.449"),
                      6: ("19.75","-70.45"), 11: ("19.75","-70.2"), 15: ("19.749","-70.451")}
            for number, baths, area, price, location, kind, purpose, currency, bedrooms, roi, pool in fixtures:
                coordinates = points.get(number, (None, None))
                db.add(Listing(id=UUID(int=number), title=f"Synthetic dimensions {number}",
                    description="Synthetic public facts", location=location, type=kind, transaction=purpose,
                    currency=currency, price=price, price_per_month=1500 if number==6 else 350 if number==14 else None,
                    price_per_day=60 if number==6 else 25 if number==14 else None,
                    bedrooms=bedrooms, bathrooms=Decimal(baths) if baths is not None else None,
                    area_sqft=area, roi=roi, features=["Pool"] if pool else [], images=[], submitted_by=owner.id,
                    status="archived" if number==9 else "pending_approval" if number==10 else "active",
                    latitude=coordinates[0], longitude=coordinates[1],
                    owner_paypal_email="PRIVATE-OWNER-PAYMENT@example.invalid", co_listing_notes="PRIVATE-CO-LISTING-NOTES",
                    source_ref=f"PRIVATE-SOURCE-{number}", created_at=datetime(2026,1,1,tzinfo=timezone.utc)))
            db.flush()
            for number in (1,2,11,15):
                lat,lng=points[number]
                db.add(ListingLocationReview(listing_id=UUID(int=number), review_status="verified", public_precision="exact",
                    latitude=lat, longitude=lng, source_reference="PRIVATE-LOCATION-EVIDENCE"))
            db.add(ListingLocationReview(listing_id=UUID(int=4), review_status="needs_review", public_precision="hidden"))
            db.commit()

    @classmethod
    def snapshot(cls):
        with cls.engine.connect() as db:
            return {name: db.execute(text(f"SELECT coalesce(jsonb_agg(to_jsonb(t) ORDER BY {key}),'[]'::jsonb)::text FROM {name} t")).scalar_one()
                    for name,key in (("users","id"),("listings","id"),("listing_location_reviews","listing_id"))}

    @classmethod
    def cleanup_owned_schema(cls):
        if hasattr(cls,"client"):
            cls.client.close()
        if hasattr(cls,"engine"):
            cls.engine.dispose()
        if hasattr(cls,"schema"):
            assert re.fullmatch(r"listing_dimensions_test_[0-9a-f]{32}",cls.schema)
            with cls.bootstrap.begin() as db:
                db.execute(text(f'DROP SCHEMA IF EXISTS "{cls.schema}" CASCADE'))
                assert db.execute(text("SELECT 1 FROM pg_namespace WHERE nspname=:name"),{"name":cls.schema}).scalar() is None
        if hasattr(cls,"bootstrap"):
            cls.bootstrap.dispose()

    def tearDown(self):
        self.assertEqual(self.snapshot(),self.original_rows)

    def get(self, endpoint="/listings", params=(), status=200):
        cls=type(self)
        cls.db_calls,cls.statements=0,[]
        cls.api_active=True
        try:
            response=self.client.get(endpoint,params=list(params))
        finally:
            cls.api_active=False
        self.assertEqual(response.status_code,status,response.text)
        self.assertEqual(response.headers.get("cache-control"),"no-store")
        return response.json()

    def ids(self,result):
        return {UUID(item["id"]).int for item in result["items"]}

    def test_omission_and_unit_only_keep_legacy_unknown_area_and_bathrooms(self):
        baseline=self.get()
        self.assertEqual(baseline["total"],13)
        self.assertTrue({4,5,7,14}<=self.ids(baseline))
        for unit in ("m2","sqft"):
            self.assertEqual(self.get(params=[("area_unit",unit)]),baseline)
        self.assertEqual(self.get("/listings/map")["total"],13)

    def test_half_bath_minimum_zero_and_database_maximum(self):
        for value,expected in (("0",{1,2,3,5,6,7,8,11,12,13,15}),
                               ("2.5",{1,2,7,11,12,13,15}),("99.5",{7,15})):
            params=[("baths",value)]
            result=self.get(params=params)
            self.assertEqual(self.ids(result),expected)
            self.assertEqual(self.get("/listings/map",params)["total"],len(expected))

    def test_imperial_range_is_inclusive_and_excludes_unknown_nonpositive_area(self):
        params=[("min_area","1000"),("max_area","1001"),("area_unit","sqft")]
        self.assertEqual(self.ids(self.get(params=params)),{1,2,11,15})
        positive=self.get(params=[("min_area","0"),("area_unit","sqft")])
        self.assertEqual(positive["total"],10)
        self.assertFalse({4,5,7}&self.ids(positive))
        self.assertEqual(self.get("/listings/map",params)["total"],4)

    def test_metric_exact_boundaries_and_eight_decimal_neighbors(self):
        for low,high,expected in (("92.90304","92.90304",{1,11,15}),
                                  ("92.90304001","92.99594304",{2}),
                                  ("92.81013696","92.90303999",{3})):
            params=[("min_area",low),("max_area",high)]
            self.assertEqual(self.ids(self.get(params=params)),expected)
            self.assertEqual(self.get("/listings/map",params)["total"],len(expected))

    def test_zero_max_and_upper_limit_in_either_unit_do_not_overflow(self):
        for endpoint in ("/listings","/listings/map"):
            for unit in ("m2","sqft"):
                self.assertEqual(self.get(endpoint,[("max_area","0"),("area_unit",unit)])["total"],0)
                self.assertEqual(self.get(endpoint,[("max_area","2000000000"),("area_unit",unit)])["total"],10)
        params=[("min_area","2000000000"),("max_area","2000000000"),("area_unit","sqft")]
        self.assertEqual(self.ids(self.get(params=params)),{13})

    def test_dimensions_combine_with_existing_facets_currency_and_legacy_rental_prices(self):
        params=[("baths","2.5"),("min_area","1000"),("max_area","1500"),("area_unit","sqft"),
                ("purpose","sale"),("types","villa"),("locations","Cabarete"),("beds","3"),
                ("min_roi","7"),("features","Pool"),("price_currency","USD"),("max_price","120000")]
        self.assertEqual(self.ids(self.get(params=params)),{1,12})
        self.assertEqual(self.get("/listings/map",params)["total"],2)
        legacy=[("baths","1.5"),("min_area","1000"),("area_unit","sqft"),("purpose","rent"),("max_price","1")]
        self.assertEqual(self.ids(self.get(params=legacy)),{6})

    def test_pagination_count_median_and_average_share_the_dimension_base(self):
        params=[("baths","2.5"),("min_area","1000"),("max_area","1500"),("area_unit","sqft"),
                ("purpose","sale"),("price_currency","USD"),("sort","low"),("page_size","2")]
        first=self.get(params=params)
        second=self.get(params=params+[("page","2")])
        third=self.get(params=params+[("page","3")])
        self.assertEqual([UUID(item["id"]).int for page in (first,second,third) for item in page["items"]],[1,11,12,15,2])
        for page in (first,second,third):
            self.assertEqual(page["total"],5)
            self.assertEqual(page["median_price"],120000)
            self.assertAlmostEqual(page["avg_roi"],8.4)

    def test_map_area_counts_viewport_and_limit_use_same_full_filter_base(self):
        params=[("baths","2.5"),("min_area","1000"),("max_area","1500"),("area_unit","sqft"),
                ("purpose","sale"),("price_currency","USD")]
        result=self.get("/listings/map",params+[("limit","1"),("south","19.74"),("north","19.76"),
                                               ("west","-70.46"),("east","-70.44")])
        self.assertEqual((result["total"],result["mapped_total"],result["unmapped_total"],result["viewport_total"],result["returned"]),(5,4,1,3,1))
        self.assertTrue(result["truncated"])
        self.assertEqual(result["areas"],[{"location":"Cabarete","count":1}])

    def test_radius_and_polygon_share_filtered_points_and_unlocated_count(self):
        base=[("baths","2.5"),("min_area","1000"),("max_area","1500"),("area_unit","sqft"),
              ("purpose","sale"),("price_currency","USD")]
        for shape in ("radius,19.75,-70.45,4","polygon,19.74,-70.46,19.74,-70.44,19.76,-70.44,19.76,-70.46"):
            params=base+[("spatial",shape)]
            cards=self.get(params=params)
            mapped=self.get("/listings/map",params)
            self.assertEqual(self.ids(cards),{1,2,15})
            self.assertEqual(self.ids(mapped),self.ids(cards))
            self.assertEqual((cards["total"],mapped["total"],mapped["mapped_total"]),(3,3,3))
            self.assertEqual(cards["median_price"],150000)
            self.assertEqual(cards["spatial_excluded_unlocated"],1)
            self.assertEqual(mapped["spatial_excluded_unlocated"],1)

    def test_invalid_or_duplicate_new_inputs_fail_generic_no_store_before_query(self):
        invalid=[[('baths','2.25')],[('baths','100')],[('baths','-1')],[('baths','NaN')],
                 [('min_area','-1')],[('max_area','Infinity')],[('max_area','2000000001')],
                 [('min_area','1e-9')],[('min_area','10'),('max_area','9')],[('area_unit','ft2')],
                 [('min_area','PRIVATE-INVALID<script>')]]
        invalid += [[(name,value),(name,value)] for name,value in
                    (("baths","0"),("min_area","0"),("max_area","1"),("area_unit","m2"))]
        for endpoint in ("/listings","/listings/map"):
            for params in invalid:
                with self.subTest(endpoint=endpoint,params=params):
                    self.assertEqual(self.get(endpoint,params,status=422),{"detail":INVALID_DIMENSIONS})
                    self.assertEqual(type(self).db_calls,0)
                    self.assertEqual(type(self).statements,[])

    def test_readonly_queries_preserve_private_projection_and_all_fixture_rows(self):
        params=[("baths","0"),("min_area","0"),("area_unit","sqft")]
        for endpoint in ("/listings","/listings/map"):
            result=self.get(endpoint,params)
            serialized=json.dumps(result)
            for private in ("PRIVATE-","owner_paypal_email","co_listing_notes","source_ref","submitted_by"):
                if private=="submitted_by" and endpoint=="/listings":
                    continue
                self.assertNotIn(private,serialized)
            if endpoint=="/listings":
                self.assertTrue(all(row["submitted_by_email"] is None for row in result["items"]))
                self.assertFalse({9,10}&self.ids(result))
        self.assertEqual(self.snapshot(),self.original_rows)


if __name__ == "__main__":
    unittest.main()
