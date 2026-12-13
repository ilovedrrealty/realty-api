"""Pure dimension contracts: no configuration, database or provider imports."""
from decimal import Decimal
from fractions import Fraction
import unittest

from utils.listing_dimensions import INVALID_DIMENSIONS, ListingDimensions, parse_listing_dimensions


class ListingDimensionValueTests(unittest.TestCase):
    def test_defaults_explicit_zero_and_legacy_repeated_facets(self):
        self.assertEqual(parse_listing_dimensions([]), ListingDimensions())
        result = parse_listing_dimensions([("baths", "0"), ("min_area", "0"),
                                           ("locations", "Cabarete"), ("locations", "Sosua")])
        self.assertEqual((result.baths, result.min_area, result.area_unit), (Decimal(0), Decimal(0), "m2"))
        self.assertEqual(parse_listing_dimensions([("max_area", "0e99999")]).max_area, Decimal(0))

    def test_half_bath_steps_and_finite_bounds_are_strict(self):
        for value in ("0", ".5", "2.5", "99.5", "2.50000000"):
            with self.subTest(value=value):
                self.assertEqual(parse_listing_dimensions([("baths", value)]).baths, Decimal(value))
        for value in ("-1", "-0", "100", "2.25", "NaN", "Infinity", "1e99999", "", "1_0"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, INVALID_DIMENSIONS):
                parse_listing_dimensions([("baths", value)])

    def test_decimal_area_precision_range_and_reverse_bounds(self):
        for value in ("0", "0.00000001", "92.90304001", "2000000000", "2e9"):
            with self.subTest(value=value):
                self.assertEqual(parse_listing_dimensions([("min_area", value)]).min_area, Decimal(value))
        for pairs in ([('min_area', '-1')], [('max_area', '2000000000.00000001')],
                      [('min_area', '1e-9')], [('max_area', '1.000000000')],
                      [('min_area', 'NaN')], [('max_area', 'Infinity')],
                      [('min_area', '2'), ('max_area', '1')], [('min_area', '9'*65)]):
            with self.subTest(pairs=pairs), self.assertRaisesRegex(ValueError, INVALID_DIMENSIONS):
                parse_listing_dimensions(pairs)

    def test_conversion_preserves_inclusive_integer_square_foot_boundaries(self):
        for integer in (1, 999, 1000, 1001, 2000000000, 2147483647):
            metric = Decimal(integer) * Decimal("0.09290304")
            result = parse_listing_dimensions([("min_area", str(metric))])
            self.assertEqual(result.square_feet(result.min_area), Decimal(integer))
            for delta in (Decimal("-0.00000001"), Decimal("0.00000001")):
                bound = metric + delta
                value = result.square_feet(bound)
                exact = Fraction(bound) / Fraction(Decimal("0.09290304"))
                self.assertEqual(value < integer, exact < integer)
                self.assertEqual(value > integer, exact > integer)
        imperial = parse_listing_dimensions([("min_area", "1000.00000001"), ("area_unit", "sqft")])
        self.assertEqual(imperial.square_feet(imperial.min_area), Decimal("1000.00000001"))

    def test_duplicate_new_fields_and_unsupported_units_are_rejected(self):
        for name, value in (("baths", "2.5"), ("min_area", "10"), ("max_area", "20"), ("area_unit", "m2")):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, INVALID_DIMENSIONS):
                parse_listing_dimensions([(name, value), (name, value)])
        for unit in ("m²", "ft2", "SQFT", "", "m2&baths=0"):
            with self.subTest(unit=unit), self.assertRaisesRegex(ValueError, INVALID_DIMENSIONS):
                parse_listing_dimensions([("area_unit", unit)])


if __name__ == "__main__":
    unittest.main()
