"""Tests against the vendor's real servers (opt-in: see conftest.py).

Each replays the cases of tests/restful (v1/vendor.py and v2/vendor.py: see
tests/restful/cases.py), and checks that the vendor still answers as listed: in its
status, its content type, and its shape (as validated by the schema modules), but not
its values. A recorded case's answer is one that tests/restful mocks; a probe's is not
(it is of the vendor's API, not of the client's): so this suite covers more than
tests/restful does.
"""
