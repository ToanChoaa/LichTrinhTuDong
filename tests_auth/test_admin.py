"""Khu vực quản trị: phân quyền 401/403, CSRF, sửa/xóa người dùng, quy tắc admin cuối cùng, báo cáo mô hình."""
import unittest
from datetime import datetime
from decimal import Decimal
from unittest import mock

from sqlalchemy import text

from app.extensions import db
from app.models import NguoiDung
from app.routes import performance
from tests_auth.helpers import CSRF, AuthTestCase, add_user, login, rand_pw

ADMIN_ROUTES = [
    ("GET", "/api/admin/users"),
    ("POST", "/api/admin/users"),
    ("PATCH", "/api/admin/users/1"),
    ("DELETE", "/api/admin/users/1"),
    ("POST", "/api/admin/users/1/reset-password"),
    ("GET", "/api/admin/password-requests"),
    ("GET", "/api/admin/models/performance"),
]


class AdminAccessTests(AuthTestCase):
    def call(self, client, method, path, **kw):
        return client.open(path, method=method, headers=CSRF, json=kw.get("json", {}))

    def test_every_admin_route_is_401_without_login_and_403_for_a_plain_user(self):
        pw = rand_pw()
        add_user(self.app, "plain", pw)
        anon, user = self.app.test_client(), self.app.test_client()
        login(user, "plain", pw)
        for method, path in ADMIN_ROUTES:
            with self.subTest(route=f"{method} {path}"):
                self.assertEqual(self.call(anon, method, path).status_code, 401)
                self.assertEqual(self.call(user, method, path).status_code, 403)

    def test_the_route_list_above_is_exactly_what_the_blueprint_exposes(self):
        exposed = sorted((m, r.rule.replace("<int:user_id>", "1")) for r in self.app.url_map.iter_rules()
                         if r.rule.startswith("/api/admin/") for m in r.methods if m in ("GET", "POST", "PATCH", "DELETE"))
        self.assertEqual(exposed, sorted(ADMIN_ROUTES))

    def test_admin_writes_without_the_csrf_header_are_403_even_for_an_admin(self):
        pw = rand_pw()
        add_user(self.app, "boss", pw, role="admin")
        login(self.client, "boss", pw)
        self.assertEqual(self.client.post("/api/admin/users", json={}).status_code, 403)
        self.assertEqual(self.client.patch("/api/admin/users/1", json={}).status_code, 403)
        self.assertEqual(self.client.delete("/api/admin/users/1").status_code, 403)

    def test_responses_never_contain_the_password_hash(self):
        pw = rand_pw()
        add_user(self.app, "boss", pw, role="admin")
        login(self.client, "boss", pw)
        body = self.client.get("/api/admin/users").get_data(as_text=True)
        self.assertNotIn("mat_khau_bam", body)
        self.assertNotIn("scrypt:", body)


class AdminUserRulesTests(AuthTestCase):
    def setUp(self):
        super().setUp()
        self.pw = rand_pw()
        self.admin_id = add_user(self.app, "boss", self.pw, role="admin")
        self.user_id = add_user(self.app, "staff", rand_pw())
        login(self.client, "boss", self.pw)

    def patch(self, uid, **body):
        return self.client.patch(f"/api/admin/users/{uid}", json=body, headers=CSRF)

    def delete(self, uid):
        return self.client.delete(f"/api/admin/users/{uid}", headers=CSRF)

    # ---- sửa ----
    def test_edit_name_and_email(self):
        r = self.patch(self.user_id, ho_ten="  Nguyễn Văn A ", email="New.Mail@Example.test")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()["data"]
        self.assertEqual((data["ho_ten"], data["email"]), ("Nguyễn Văn A", "new.mail@example.test"))
        self.assertEqual(self.patch(self.user_id, ho_ten="").get_json()["data"]["ho_ten"], None)

    def test_edit_validation(self):
        self.assertEqual(self.patch(self.user_id, email="not-an-email").status_code, 400)
        self.assertEqual(self.patch(self.user_id, email="a" * 96 + "@x.io").status_code, 400)
        self.assertEqual(self.patch(self.user_id, ho_ten="x" * 101).status_code, 400)
        self.assertEqual(self.patch(self.user_id, ho_ten=123).status_code, 400)

    def test_email_must_be_unique_case_insensitively_with_a_reason_code(self):
        r = self.patch(self.user_id, email="BOSS@example.test")  # boss's email is boss@example.test
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()["reason"], "EMAIL_TAKEN")
        self.assertEqual(self.patch(self.user_id, email="staff@EXAMPLE.test").status_code, 200)  # own email unchanged is fine

    def test_edit_keeps_working_with_role_and_active_flags(self):
        r = self.patch(self.user_id, vai_tro="admin", dang_hoat_dong=False, ho_ten="X")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()["data"]
        self.assertEqual((d["vai_tro"], d["dang_hoat_dong"], d["ho_ten"]), ("admin", False, "X"))

    # ---- quy tắc admin cuối cùng ----
    def test_last_active_admin_cannot_be_demoted_or_disabled(self):
        for body in ({"vai_tro": "user"}, {"dang_hoat_dong": False}):
            r = self.patch(self.admin_id, **body)
            self.assertEqual(r.status_code, 409)
            self.assertEqual(r.get_json()["reason"], "LAST_ADMIN")
        self.assertTrue(self.user_row("boss").dang_hoat_dong)

    def test_an_admin_can_step_down_when_another_active_admin_exists(self):
        add_user(self.app, "boss2", rand_pw(), role="admin")
        self.assertEqual(self.patch(self.admin_id, vai_tro="user").status_code, 200)

    # ---- xóa ----
    def test_delete_a_plain_user(self):
        self.assertEqual(self.delete(self.user_id).status_code, 200)
        self.assertEqual(self.client.get("/api/admin/users").get_json()["data"].__len__(), 1)
        self.assertEqual(self.delete(self.user_id).status_code, 404)

    def test_an_admin_cannot_delete_their_own_account_even_with_another_admin(self):
        add_user(self.app, "boss2", rand_pw(), role="admin")
        r = self.delete(self.admin_id)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()["reason"], "SELF_DELETE")
        self.assertIsNotNone(self.user_row("boss"))

    def test_another_admin_can_be_deleted_while_the_actor_stays(self):
        other = add_user(self.app, "boss2", rand_pw(), role="admin")
        self.assertEqual(self.delete(other).status_code, 200)

    def test_delete_is_refused_when_related_chatbot_conversations_exist(self):
        with self.app.app_context():
            db.session.execute(text("INSERT INTO cuoc_hoi_thoai_chatbot (ma_hoi_thoai, ma_nguoi_dung, kenh) VALUES (1, :u, 'WEB')"),
                               {"u": self.user_id})
            db.session.commit()
        r = self.delete(self.user_id)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()["reason"], "HAS_RELATED_DATA")
        self.assertIn("vô hiệu hóa", r.get_json()["error"])
        self.assertTrue(self.user_row("staff").dang_hoat_dong)  # untouched; disabling is still possible
        self.assertEqual(self.patch(self.user_id, dang_hoat_dong=False).status_code, 200)

    def test_the_last_admin_rule_also_guards_deletion_in_code(self):
        """The actor is always an active admin, so the only way to hit the rule is a stale actor: simulate it."""
        from app.routes import admin
        with mock.patch.object(admin, "current_user", return_value=None):
            r = self.delete(self.admin_id)  # actor unknown -> self check skipped -> last-admin rule must still refuse
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()["reason"], "LAST_ADMIN")


ROW = lambda **o: {"ma_co_phieu": 1, "ky_hieu": "FPT", "ten_cong_ty": "FPT Corp", "ma_mo_hinh": 10, "loai_mo_hinh": "LSTM",
                   "la_mo_hinh_tot_nhat": False, "ngay_huan_luyen": datetime(2026, 10, 1, 8, 0), **o}


class ShapeRowsTests(unittest.TestCase):
    def test_symbol_without_any_model_still_gets_a_no_data_row(self):
        rows = performance.shape_rows([ROW(ma_mo_hinh=None, loai_mo_hinh=None, ngay_huan_luyen=None)], {}, "TEST")
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["co_du_lieu"])
        self.assertIsNone(rows[0]["loai_mo_hinh"])
        self.assertIsNone(rows[0]["mae"])

    def test_model_without_metrics_is_no_data_not_zero(self):
        row = performance.shape_rows([ROW()], {}, "TEST")[0]
        self.assertFalse(row["co_du_lieu"])
        self.assertTrue(all(row[f] is None for f in ("mae", "mse", "rmse", "r2")))

    def test_metrics_are_numbers_and_mse_is_derived_only_when_missing(self):
        metrics = {10: {"mae": Decimal("0.0123"), "mse": None, "rmse": Decimal("0.05"), "r2": Decimal("0.4"),
                        "do_chinh_xac_huong": Decimal("55.5"), "ngay_danh_gia": datetime(2026, 10, 2)}}
        row = performance.shape_rows([ROW()], metrics, "TEST")[0]
        self.assertEqual((row["mae"], row["rmse"], row["r2"]), (0.0123, 0.05, 0.4))
        self.assertEqual(row["mse"], 0.0025)
        self.assertTrue(row["mse_tinh_tu_rmse"])
        self.assertTrue(row["co_du_lieu"])
        both = performance.shape_rows([ROW()], {10: {"mae": 1, "mse": Decimal("9"), "rmse": Decimal("2"), "r2": 0}}, "TEST")[0]
        self.assertEqual(both["mse"], 9.0)  # DB value wins
        self.assertFalse(both["mse_tinh_tu_rmse"])

    def test_rows_are_ordered_by_symbol_then_model_type(self):
        rows = performance.shape_rows([ROW(ky_hieu="VNM", loai_mo_hinh="LSTM", ma_mo_hinh=3),
                                       ROW(ky_hieu="FPT", loai_mo_hinh="XGBOOST", ma_mo_hinh=2),
                                       ROW(ky_hieu="FPT", loai_mo_hinh="LINEAR_REGRESSION", ma_mo_hinh=1)], {}, "TEST")
        self.assertEqual([(r["ky_hieu"], r["loai_mo_hinh"]) for r in rows],
                         [("FPT", "LINEAR_REGRESSION"), ("FPT", "XGBOOST"), ("VNM", "LSTM")])

    def test_bundle_metrics_fill_only_what_nothing_else_provides(self):
        bundle = {("FPT", "LSTM"): {"mae": 0.03, "mse": 0.0016, "rmse": 0.04, "r2": -0.1}}
        row = performance.shape_rows([ROW()], {}, "VAL", bundle_metrics=bundle)[0]
        self.assertEqual((row["nguon"], row["mae"], row["r2"], row["co_du_lieu"]), ("bundle_walk_forward", 0.03, -0.1, True))
        self.assertIsNone(row["so_mau"])
        stored = performance.shape_rows([ROW()], {10: {"mae": 1, "mse": 1, "rmse": 1, "r2": 1}}, "VAL", bundle_metrics=bundle)[0]
        self.assertEqual((stored["nguon"], stored["mae"]), ("luu_san", 1.0))  # stored numbers win
        other = performance.shape_rows([ROW(ky_hieu="HPG")], {}, "VAL", bundle_metrics=bundle)[0]
        self.assertFalse(other["co_du_lieu"])  # no bundle entry for this stock/model: still "no data", never invented

    def test_bundle_has_validation_and_test_but_never_train(self):
        self.assertEqual(performance.load_bundle_metrics("TRAIN"), {})
        for tap in ("VAL", "TEST"):
            data = performance.load_bundle_metrics(tap)
            self.assertEqual(len(data), 25)
            self.assertIn(("FPT", "SVR"), data)
        self.assertEqual(performance.load_bundle_metrics("VAL", root="/no/such/folder"), {})


class PerformanceEndpointTests(AuthTestCase):
    """The database queries are replaced by fixtures: only access control, parameters and JSON shape are tested here."""

    def setUp(self):
        super().setUp()
        self.pw = rand_pw()
        add_user(self.app, "plain", self.pw)
        add_user(self.app, "boss", self.pw, role="admin")
        self.pairs = []
        self.models = [ROW(), ROW(ky_hieu="HPG", ten_cong_ty="Hoa Phat", ma_co_phieu=2, ma_mo_hinh=None, loai_mo_hinh=None,
                                  ngay_huan_luyen=None)]
        patches = [mock.patch.object(performance, "fetch_models", side_effect=lambda ky=None: self.models),
                   mock.patch.object(performance, "fetch_metrics", side_effect=lambda tap: {10: {"mae": 0.1, "rmse": 0.2, "r2": 0.3}}),
                   mock.patch.object(performance, "fetch_pairs", side_effect=lambda ky=None: self.pairs)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def as_(self, username):
        client = self.app.test_client()
        login(client, username, self.pw)
        return client

    def test_user_endpoint_is_login_only_and_read_only(self):
        self.assertEqual(self.app.test_client().get("/api/model-performance").status_code, 401)
        r = self.as_("plain").get("/api/model-performance")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()["data"]
        self.assertEqual((data["tap_du_lieu"], data["tong_so_dong"], data["so_dong_co_du_lieu"]), ("TEST", 2, 1))
        self.assertEqual([x["co_du_lieu"] for x in data["rows"]], [True, False])
        self.assertEqual(self.as_("plain").post("/api/model-performance", headers=CSRF).status_code, 405)

    def test_admin_endpoint_is_admin_only_and_returns_the_same_report(self):
        self.assertEqual(self.as_("plain").get("/api/admin/models/performance").status_code, 403)
        admin_rows = self.as_("boss").get("/api/admin/models/performance").get_json()["data"]
        user_rows = self.as_("plain").get("/api/model-performance").get_json()["data"]
        self.assertEqual(admin_rows, user_rows)

    def test_parameters_are_validated(self):
        client = self.as_("plain")
        self.assertEqual(client.get("/api/model-performance?tap_du_lieu=NOPE").status_code, 400)
        self.assertEqual(client.get("/api/model-performance?ky_hieu=FPT;DROP").status_code, 400)
        self.assertEqual(client.get("/api/model-performance?tap_du_lieu=val&ky_hieu=fpt").status_code, 200)


# ---- Metrics computed from stored forecasts vs realized prices (hand-checked numbers) ----
# pairs (predicted, actual): errors e = predicted - actual = 0.01, -0.01, -0.02, 0.02, 0.00
#   MAE  = (0.01 + 0.01 + 0.02 + 0.02 + 0) / 5                 = 0.012
#   MSE  = (1e-4 + 1e-4 + 4e-4 + 4e-4 + 0) / 5                 = 0.0002
#   RMSE = sqrt(0.0002)                                         = 0.0141421356
#   mean(actual) = 0.01 -> SS_tot = 0 + 1e-4 + 16e-4 + 9e-4 + 0 = 0.0026,  SS_res = 0.001
#   R2   = 1 - 0.001 / 0.0026                                   = 0.6153846
HAND = [(0.02, 0.01), (-0.01, 0.00), (0.03, 0.05), (0.00, -0.02), (0.01, 0.01)]


class ComputeMetricsTests(unittest.TestCase):
    def test_hand_checked_example(self):
        m = performance.compute_metrics(HAND)
        self.assertEqual(m["n"], 5)
        self.assertAlmostEqual(m["mae"], 0.012, places=9)
        self.assertAlmostEqual(m["mse"], 0.0002, places=9)
        self.assertAlmostEqual(m["rmse"], 0.0141421356, places=9)
        self.assertAlmostEqual(m["r2"], 0.6153846154, places=9)
        self.assertAlmostEqual(m["rmse"] ** 2, m["mse"], places=12)  # RMSE is the root of MSE

    def test_perfect_forecast_and_the_mean_forecast(self):
        perfect = performance.compute_metrics([(a, a) for a in (0.01, -0.02, 0.03)])
        self.assertEqual((perfect["mae"], perfect["mse"], perfect["rmse"], perfect["r2"]), (0.0, 0.0, 0.0, 1.0))
        actual = [0.01, 0.03, -0.01, 0.05]
        mean = sum(actual) / 4
        self.assertAlmostEqual(performance.compute_metrics([(mean, a) for a in actual])["r2"], 0.0, places=12)

    def test_constant_actuals_leave_r2_empty_but_errors_are_still_computed(self):
        m = performance.compute_metrics([(0.01, 0.02), (0.03, 0.02), (0.02, 0.02)])
        self.assertIsNone(m["r2"])
        self.assertAlmostEqual(m["mae"], 0.02 / 3, places=9)

    def test_no_pairs(self):
        self.assertEqual(performance.compute_metrics([]), {"mae": None, "mse": None, "rmse": None, "r2": None, "n": 0})

    def test_realized_return_from_two_closes(self):
        self.assertAlmostEqual(performance.realized_return(Decimal("57.1"), Decimal("57.4")), 57.4 / 57.1 - 1, places=12)
        self.assertAlmostEqual(performance.realized_return(Decimal("57.1"), Decimal("57.4")), 0.0052539404, places=9)
        for bad in ((None, 1), (1, None), (0, 5), (-3, 5)):
            self.assertIsNone(performance.realized_return(*bad))

    def test_group_pairs_skips_forecasts_without_a_realized_price(self):
        rows = [
            {"ma_mo_hinh": 1, "ngay_du_doan": datetime(2026, 10, 14), "loi_nhuan_du_doan": Decimal("0.02"),
             "gia_ngay_du_doan": Decimal("100"), "gia_thuc_te": Decimal("101"), "ngay_thuc_te": datetime(2026, 10, 21)},
            {"ma_mo_hinh": 1, "ngay_du_doan": datetime(2026, 11, 4), "loi_nhuan_du_doan": Decimal("0.01"),
             "gia_ngay_du_doan": Decimal("100"), "gia_thuc_te": None, "ngay_thuc_te": None},  # target still in the future
            {"ma_mo_hinh": 2, "ngay_du_doan": datetime(2026, 10, 14), "loi_nhuan_du_doan": Decimal("-0.01"),
             "gia_ngay_du_doan": Decimal("50"), "gia_thuc_te": Decimal("49"), "ngay_thuc_te": datetime(2026, 10, 22)},
        ]
        grouped = performance.group_pairs(rows)
        self.assertEqual(sorted(grouped), [1, 2])
        self.assertEqual(len(grouped[1]["pairs"]), 1)
        self.assertAlmostEqual(grouped[1]["pairs"][0][1], 0.01, places=12)
        self.assertEqual(grouped[1]["last_date"], datetime(2026, 10, 21))


class ComputedRowsTests(unittest.TestCase):
    def computed(self, pairs, last=datetime(2026, 10, 28)):
        return {10: {"pairs": pairs, "last_date": last}}

    def test_enough_samples_gives_computed_numbers_with_source_and_sample_count(self):
        row = performance.shape_rows([ROW()], {}, "TEST", self.computed(HAND))[0]
        self.assertTrue(row["co_du_lieu"])
        self.assertEqual((row["nguon"], row["so_mau"]), ("tinh_tu_du_bao", 5))
        self.assertEqual((row["mae"], row["mse"], row["rmse"], row["r2"]), (0.012, 0.0002, 0.014142, 0.615385))
        self.assertFalse(row["mse_tinh_tu_rmse"])  # MSE here is computed directly, not derived from RMSE
        self.assertTrue(row["ngay_danh_gia"].startswith("2026-10-28"))

    def test_fewer_than_the_minimum_samples_is_still_no_data_but_reports_how_many_there_are(self):
        row = performance.shape_rows([ROW()], {}, "TEST", self.computed(HAND[:4]))[0]
        self.assertFalse(row["co_du_lieu"])
        self.assertIsNone(row["nguon"])
        self.assertEqual(row["so_mau"], 4)
        self.assertTrue(all(row[f] is None for f in ("mae", "mse", "rmse", "r2")))

    def test_the_minimum_is_five(self):
        self.assertEqual(performance.MIN_SAMPLES, 5)
        self.assertTrue(performance.shape_rows([ROW()], {}, "TEST", self.computed(HAND))[0]["co_du_lieu"])
        self.assertFalse(performance.shape_rows([ROW()], {}, "TEST", self.computed(HAND[:4]))[0]["co_du_lieu"])

    def test_stored_numbers_win_over_computed_ones(self):
        stored = {10: {"mae": Decimal("0.5"), "mse": Decimal("0.4"), "rmse": Decimal("0.63"), "r2": Decimal("0.1"),
                       "so_mau_huong": 40, "ngay_danh_gia": datetime(2026, 9, 1)}}
        row = performance.shape_rows([ROW()], stored, "TEST", self.computed(HAND))[0]
        self.assertEqual((row["nguon"], row["so_mau"], row["mae"]), ("luu_san", 40, 0.5))

    def test_a_model_with_no_forecasts_and_a_symbol_with_no_model_stay_no_data(self):
        rows = performance.shape_rows(
            [ROW(), ROW(ky_hieu="VNM", ma_co_phieu=3, ma_mo_hinh=None, loai_mo_hinh=None, ngay_huan_luyen=None)], {}, "TEST", {})
        self.assertEqual([(r["co_du_lieu"], r["so_mau"], r["nguon"]) for r in rows], [(False, None, None), (False, None, None)])


class ComputedEndpointTests(AuthTestCase):
    """fetch_models / fetch_pairs / fetch_metrics are fixtures: checks wiring, dataset rule and payload counters."""

    def setUp(self):
        super().setUp()
        self.pw = rand_pw()
        add_user(self.app, "plain", self.pw)
        self.calls = []
        pairs = [{"ma_mo_hinh": 10, "ngay_du_doan": datetime(2026, 10, 14 + i), "loi_nhuan_du_doan": Decimal(str(p)),
                  "gia_ngay_du_doan": Decimal("100"), "gia_thuc_te": Decimal(str(100 * (1 + a))), "ngay_thuc_te": datetime(2026, 10, 21 + i)}
                 for i, (p, a) in enumerate(HAND)]
        for p in [mock.patch.object(performance, "fetch_models", side_effect=lambda ky=None: [ROW()]),
                  mock.patch.object(performance, "fetch_metrics", side_effect=lambda tap: {}),
                  mock.patch.object(performance, "fetch_pairs", side_effect=lambda ky=None: (self.calls.append(ky), pairs)[1])]:
            p.start()
            self.addCleanup(p.stop)
        self.client = self.app.test_client()
        login(self.client, "plain", self.pw)

    def test_test_dataset_is_computed_from_forecasts(self):
        data = self.client.get("/api/model-performance").get_json()["data"]
        row = data["rows"][0]
        self.assertEqual((data["so_mau_toi_thieu"], data["so_dong_tinh_tu_du_bao"], data["so_dong_co_du_lieu"]), (5, 1, 1))
        self.assertEqual((row["nguon"], row["so_mau"]), ("tinh_tu_du_bao", 5))
        self.assertAlmostEqual(row["mae"], 0.012, places=6)
        self.assertAlmostEqual(row["r2"], 0.615385, places=6)

    def test_train_and_val_never_use_the_forecast_fallback(self):
        for tap, with_data, source in (("TRAIN", 0, None), ("VAL", 1, "bundle_walk_forward")):
            data = self.client.get(f"/api/model-performance?tap_du_lieu={tap}").get_json()["data"]
            self.assertEqual((data["so_dong_co_du_lieu"], data["so_dong_tinh_tu_du_bao"]), (with_data, 0))
            self.assertEqual(data["rows"][0]["nguon"], source)  # VAL: delivered bundle report; TRAIN: nothing to show
        self.assertEqual(self.calls, [])  # the pairs query was not even issued

    def test_symbol_filter_is_passed_to_the_pairs_query(self):
        self.client.get("/api/model-performance?ky_hieu=fpt")
        self.assertEqual(self.calls, ["FPT"])



if __name__ == "__main__":
    unittest.main()
