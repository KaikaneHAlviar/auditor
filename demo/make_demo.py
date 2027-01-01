"""Create a small Git project with three changes to review: python demo/make_demo.py FOLDER"""

from pathlib import Path
import subprocess
import sys

BEFORE = '''"""Order totals. All amounts are whole cents."""

SHIPPING = 495
FREE_SHIPPING_FROM = 5000


def order_total(prices):
    subtotal = sum(prices)
    shipping = 0 if subtotal >= FREE_SHIPPING_FROM else SHIPPING
    return subtotal + shipping
'''

# Shipping is decided before the discount, so a discounted order below the limit still ships free.
HIDDEN_DEFECT = BEFORE.replace("def order_total(prices):", "def order_total(prices, discount=0):").replace(
    "    return subtotal + shipping", "    return subtotal - discount + shipping")

CORRECT = BEFORE.replace("def order_total(prices):", "def order_total(prices, discount=0):").replace(
    "subtotal = sum(prices)", "subtotal = sum(prices) - discount")

BROKEN_TEST = CORRECT.replace("subtotal >= FREE", "subtotal > FREE")

TESTS = '''from shop import order_total


def test_small_order_pays_shipping():
    assert order_total([1000]) == 1495


def test_order_at_the_limit_ships_free():
    assert order_total([2500, 2500]) == 5000
'''

MORE_TESTS = TESTS + '''

def test_discount_is_subtracted():
    assert order_total([1000], discount=200) == 1295
'''


def main(folder):
    folder.mkdir(parents=True)

    def git(*args):
        subprocess.run(["git", "-C", folder, "-c", "user.name=demo", "-c", "user.email=demo@example.com", *args],
                       check=True, capture_output=True)

    def write(source, tests):
        (folder / "shop.py").write_text(source, encoding="utf-8", newline="\n")
        (folder / "test_shop.py").write_text(tests, encoding="utf-8", newline="\n")
        git("add", ".")

    git("init", "-b", "main")
    write(BEFORE, TESTS)
    git("commit", "-m", "Order totals")
    for branch, source in (("hidden-defect", HIDDEN_DEFECT), ("broken-test", BROKEN_TEST), ("correct", CORRECT)):
        git("checkout", "-b", branch, "main")
        write(source, MORE_TESTS)
        git("commit", "-m", "Add discounts")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
