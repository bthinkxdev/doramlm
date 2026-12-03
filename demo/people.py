"""Invented members: names, contact details and delivery addresses. None of them is a real person."""

from __future__ import annotations

import random
from dataclasses import dataclass

FEMALE_FIRST = [
    "Anjali", "Aswathy", "Devika", "Divya", "Fathima", "Gayathri", "Haritha", "Indu", "Jaya", "Kavya", "Lakshmi",
    "Maya", "Meera", "Nandini", "Neethu", "Parvathy", "Priya", "Remya", "Sandhya", "Sreelakshmi", "Sneha",
    "Soumya", "Swathi", "Thara", "Uma", "Vidya", "Anitha", "Bindu", "Deepa", "Rekha", "Shalini", "Sunitha",
]
MALE_FIRST = [
    "Abhilash", "Aditya", "Ajith", "Anil", "Arun", "Basil", "Deepak", "Dileep", "Gokul", "Harikrishnan", "Jacob",
    "Jithin", "Joseph", "Kiran", "Manoj", "Mohammed", "Naveen", "Nikhil", "Praveen", "Rahul", "Rajesh", "Ramesh",
    "Sajeev", "Sandeep", "Shibu", "Sreejith", "Suresh", "Thomas", "Unni", "Vineeth", "Vishnu", "Yadhu",
]
LAST = [
    "Nair", "Menon", "Pillai", "Kurup", "Varma", "Iyer", "Namboothiri", "Panicker", "Warrier", "Thomas",
    "Mathew", "George", "Joseph", "Philip", "Varghese", "Abraham", "Kuriakose", "Sebastian", "Rahman", "Hameed",
    "Ismail", "Basheer", "Krishnan", "Raman", "Sharma", "Reddy", "Gopinath", "Balakrishnan", "Chandran", "Das",
]

# Real towns and post office areas with their PIN codes: (city, post office, PIN).
PLACES = [
    ("Kochi", "Ernakulam H.O", "682011"), ("Aluva", "Aluva H.O", "683101"), ("Thrissur", "Thrissur H.O", "680001"),
    ("Kozhikode", "Kozhikode H.O", "673001"), ("Thiruvananthapuram", "Thiruvananthapuram H.O", "695001"),
    ("Kannur", "Kannur H.O", "670001"), ("Kollam", "Kollam H.O", "691001"), ("Palakkad", "Palakkad H.O", "678001"),
    ("Kottayam", "Kottayam H.O", "686001"), ("Alappuzha", "Alappuzha H.O", "688001"),
    ("Perumbavoor", "Perumbavoor S.O", "683542"), ("Muvattupuzha", "Muvattupuzha S.O", "686661"),
]
STREETS = ["Market Road", "Temple Road", "Station Road", "Church Road", "Lake View Lane", "Palace Road", "Mill Lane", "Canal Road"]


@dataclass(frozen=True)
class Person:
    index: int
    full_name: str
    female: bool
    mature: bool
    username: str
    email: str
    mobile: str
    city: str
    post_office: str
    pincode: str
    line1: str
    seed: int

    @property
    def first_name(self) -> str:
        return self.full_name.split()[0]


def make_people(count: int, seed: int) -> list[Person]:
    """``count`` distinct people; the same seed always gives the same ones."""
    rng = random.Random(seed)
    used_names: set[str] = set()
    people: list[Person] = []
    attempts = 0
    while len(people) < count:
        attempts += 1
        female = rng.random() < 0.48
        first = rng.choice(FEMALE_FIRST if female else MALE_FIRST)
        last = rng.choice(LAST)
        name = f"{first} {last}"
        if name in used_names and attempts < 5000:
            continue
        used_names.add(name)
        number = len(people)
        city, post_office, pincode = rng.choice(PLACES)
        people.append(
            Person(
                index=number,
                full_name=name,
                female=female,
                mature=rng.random() < 0.35,
                username=f"{first}.{last}".lower() if f"{first}.{last}".lower() not in {p.username for p in people} else f"{first}.{last}{number}".lower(),
                email=f"{first}.{last}{number if number else ''}@example.com".lower(),
                mobile=f"9{rng.randrange(10**8, 10**9):09d}"[:10],
                city=city,
                post_office=post_office,
                pincode=pincode,
                line1=f"{rng.randrange(1, 99)}/{rng.randrange(1, 400)} {rng.choice(STREETS)}",
                seed=seed * 1000 + number,
            )
        )
    return people


def numbered_people(count: int, seed: int) -> list[Person]:
    """The administrator, then "Member 1", "Member 2" and so on, for a presentation."""
    rng = random.Random(seed)
    people = []
    for number in range(count):
        city, post_office, pincode = rng.choice(PLACES)
        people.append(
            Person(
                index=number,
                full_name="Admin" if number == 0 else f"Member {number}",
                female=rng.random() < 0.5,
                mature=rng.random() < 0.35,
                username="admin" if number == 0 else f"member{number}",
                email="admin@example.com" if number == 0 else f"member{number}@example.com",
                mobile=f"98000000{number:02d}",
                city=city,
                post_office=post_office,
                pincode=pincode,
                line1=f"{rng.randrange(1, 99)}/{rng.randrange(1, 400)} {rng.choice(STREETS)}",
                seed=seed * 1000 + number,
            )
        )
    return people


BANKS = [("Federal Bank", "FDRL0001"), ("State Bank of India", "SBIN0070"), ("HDFC Bank", "HDFC0000"), ("ICICI Bank", "ICIC0000"),
         ("South Indian Bank", "SIBL0000"), ("Canara Bank", "CNRB0000")]
