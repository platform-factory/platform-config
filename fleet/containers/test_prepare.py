"""Exercise the public candidate generator without a registry or cluster."""

import unittest

import yaml
from prepare import render
from review import review

IMAGE = "ghcr.io/platform-factory/cart@sha256:" + "1" * 64


class Candidates(unittest.TestCase):
    def test_generates_all_four_profiles(self):
        for kind, expected in (
            ("http", ["Deployment", "Service"]),
            ("worker", ["Deployment"]),
            ("job", ["Job"]),
            ("cronjob", ["CronJob"]),
        ):
            with self.subTest(kind=kind):
                schedule = "15 8 * * 1" if kind == "cronjob" else None
                data = render(kind, "cart", "orders", IMAGE, schedule)
                docs = list(yaml.safe_load_all(data))
                self.assertEqual([d["kind"] for d in docs], expected)
                if schedule:
                    self.assertEqual(docs[0]["spec"]["schedule"], schedule)
                review(data, kind, "orders", "cart", IMAGE)
                with self.assertRaises(ValueError):
                    review(data, kind, "orders", "cart", IMAGE[:-1] + "2")

    def test_invalid_images_and_identities(self):
        for name, image in (
            ("other", IMAGE),
            ("cart", "ghcr.io/platform-factory/cart:latest"),
            ("cart", IMAGE.replace("platform-factory", "other")),
            ("cart", IMAGE[:-1]),
            ("orders", IMAGE.replace("cart", "orders")),
            ("default", IMAGE.replace("cart", "default")),
        ):
            with self.subTest(name=name, image=image), self.assertRaises(ValueError):
                render("http", name, "orders", image)

    def test_schedule_is_an_explicit_decision(self):
        for kind, schedule in (
            ("worker", "0 8 * * *"),
            ("cronjob", None),
            ("cronjob", "90 25 * * *"),
            ("cronjob", ""),
            ("pod", None),
        ):
            with self.subTest(kind=kind, schedule=schedule), self.assertRaises(ValueError):
                render(kind, "cart", "orders", IMAGE, schedule)
