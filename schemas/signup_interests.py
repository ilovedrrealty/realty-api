"""Onboarding interests are preferences, never role or permission grants."""
from typing import Literal

SignupInterest = Literal["buyer", "seller", "renter", "owner", "investor", "realtor", "professional", "property_manager"]
SIGNUP_INTERESTS = ("buyer", "seller", "renter", "owner", "investor", "realtor", "professional", "property_manager")


def normalize_signup_interests(value):
    if type(value) is not list or len(value) > len(SIGNUP_INTERESTS):
        raise ValueError("Choose supported account interests")
    if any(type(item) is not str or item not in SIGNUP_INTERESTS for item in value) or len(set(value)) != len(value):
        raise ValueError("Choose each supported account interest once")
    return [item for item in SIGNUP_INTERESTS if item in value]
