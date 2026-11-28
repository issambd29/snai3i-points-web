import json
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from .models import Attendance, ChatMessage, Classroom, CoinHandover, Homework, Manager, Product, Student, StoreOrder, Teacher

PASSWORD = 'Str0ng-Test-Pass!'


def make_user(email, first='Test', last='User', **extra):
    return User.objects.create_user(
        username=email, email=email, password=PASSWORD, first_name=first, last_name=last, **extra
    )


class ApiTestCase(TestCase):
    """Builds a small school: 1 admin, 2 teachers, 3 students, 2 classrooms."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user('admin@t.com', 'Ada', 'Admin', is_superuser=True, is_staff=True)

        cls.teacher_a = Teacher.objects.create(user=make_user('ta@t.com', 'Tara', 'A'))
        cls.teacher_b = Teacher.objects.create(user=make_user('tb@t.com', 'Tom', 'B'))
        cls.class_a = Classroom.objects.create(name='Class A', teacher=cls.teacher_a)
        cls.class_b = Classroom.objects.create(name='Class B', teacher=cls.teacher_b)

        def student(email, first, classroom, points='0', coins=0):
            s = Student.objects.create(user=make_user(email, first), points=Decimal(points), coins=coins)
            classroom.students.add(s)
            return s

        cls.s1 = student('s1@t.com', 'Sam', cls.class_a, points='25', coins=2)
        cls.s2 = student('s2@t.com', 'Sue', cls.class_a)
        cls.s3 = student('s3@t.com', 'Sid', cls.class_b)

        cls.product = Product.objects.create(name='Pen', price_coins=2, stock=3)

    def setUp(self):
        cache.clear()

    # -- helpers ------------------------------------------------------------
    def client_for(self, user, enforce_csrf=False):
        client = Client(enforce_csrf_checks=enforce_csrf)
        client.force_login(user)
        return client

    def post(self, client, url, data=None, **kw):
        return client.post(url, json.dumps(data or {}), content_type='application/json', **kw)

    def put(self, client, url, data=None):
        return client.put(url, json.dumps(data or {}), content_type='application/json')


class AuthTests(ApiTestCase):
    def test_unauthenticated_requests_get_401(self):
        for url in ('/api/app-data', '/api/messages'):
            self.assertEqual(Client().get(url).status_code, 401)
        self.assertEqual(self.post(Client(), '/api/students/s-1/points/add').status_code, 401)

    def test_signin_requires_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        res = self.post(client, '/api/auth/signin', {'email': 'ta@t.com', 'password': PASSWORD})
        self.assertEqual(res.status_code, 403)

    def test_signin_flow_with_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.get('/api/auth/user')  # sets the csrftoken cookie
        token = client.cookies['csrftoken'].value
        res = self.post(client, '/api/auth/signin', {'email': 'TA@t.com', 'password': PASSWORD},
                        HTTP_X_CSRFTOKEN=token)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['user']['role'], 'teacher')

    def test_wrong_password_and_unknown_user_look_identical(self):
        a = self.post(Client(), '/api/auth/signin', {'email': 'ta@t.com', 'password': 'nope'})
        b = self.post(Client(), '/api/auth/signin', {'email': 'ghost@t.com', 'password': 'nope'})
        self.assertEqual((a.status_code, a.json()['error']), (b.status_code, b.json()['error']))

    def test_password_is_never_defaulted(self):
        res = self.post(Client(), '/api/auth/signin', {'email': 'ta@t.com', 'password': ''})
        self.assertEqual(res.status_code, 400)

    def test_login_lockout_after_repeated_failures(self):
        for _ in range(10):
            self.post(Client(), '/api/auth/signin', {'email': 'ta@t.com', 'password': 'wrong'})
        res = self.post(Client(), '/api/auth/signin', {'email': 'ta@t.com', 'password': PASSWORD})
        self.assertEqual(res.status_code, 429)

    def test_public_signup_disabled_by_default(self):
        res = self.post(Client(), '/api/auth/signup', {
            'firstName': 'Eve', 'email': 'eve@t.com', 'password': PASSWORD})
        self.assertEqual(res.status_code, 403)
        self.assertFalse(User.objects.filter(email='eve@t.com').exists())

    @override_settings(ALLOW_PUBLIC_SIGNUP=True)
    def test_public_signup_when_enabled_validates_password(self):
        weak = self.post(Client(), '/api/auth/signup', {
            'firstName': 'Eve', 'email': 'eve@t.com', 'password': 'password123'})
        self.assertEqual(weak.status_code, 400)
        ok = self.post(Client(), '/api/auth/signup', {
            'firstName': 'Eve', 'email': 'eve@t.com', 'password': PASSWORD})
        self.assertEqual(ok.status_code, 200)

    def test_signout_requires_csrf_and_post(self):
        client = self.client_for(self.admin, enforce_csrf=True)
        self.assertEqual(client.get('/api/auth/signout').status_code, 405)
        self.assertEqual(self.post(client, '/api/auth/signout').status_code, 403)


class CsrfTests(ApiTestCase):
    def test_state_changing_endpoints_enforce_csrf(self):
        client = self.client_for(self.teacher_a.user, enforce_csrf=True)
        res = self.post(client, f'/api/students/s-{self.s1.id}/points/add', {'amount': 5})
        self.assertEqual(res.status_code, 403)
        self.s1.refresh_from_db()
        self.assertEqual(self.s1.points, Decimal('25'))


class ScopingTests(ApiTestCase):
    def ids(self, payload, key):
        return {item['id'] for item in payload[key]}

    def test_student_only_sees_own_class_and_no_foreign_contact_info(self):
        data = self.client_for(self.s1.user).get('/api/app-data').json()
        self.assertEqual(self.ids(data, 'students'), {f's-{self.s1.id}', f's-{self.s2.id}'})
        self.assertEqual(self.ids(data, 'classrooms'), {f'c-{self.class_a.id}'})
        classmate = next(s for s in data['students'] if s['id'] == f's-{self.s2.id}')
        self.assertNotIn('email', classmate['user'])
        self.assertNotIn('username', classmate['user'])
        own = next(s for s in data['students'] if s['id'] == f's-{self.s1.id}')
        self.assertEqual(own['user']['email'], 's1@t.com')

    def test_teacher_only_sees_own_and_shared_classes(self):
        data = self.client_for(self.teacher_a.user).get('/api/app-data').json()
        self.assertEqual(self.ids(data, 'classrooms'), {f'c-{self.class_a.id}'})
        self.class_b.shared_with.add(self.teacher_a)
        data = self.client_for(self.teacher_a.user).get('/api/app-data').json()
        self.assertEqual(self.ids(data, 'classrooms'), {f'c-{self.class_a.id}', f'c-{self.class_b.id}'})
        self.assertEqual(data['products'], [])

    def test_admin_sees_everything(self):
        data = self.client_for(self.admin).get('/api/app-data').json()
        self.assertEqual(len(data['students']), 3)
        self.assertEqual(len(data['teachers']), 2)


class PermissionTests(ApiTestCase):
    def test_student_cannot_award_points_or_edit_accounts(self):
        client = self.client_for(self.s1.user)
        self.assertEqual(self.post(client, f'/api/students/s-{self.s1.id}/points/add', {'amount': 50}).status_code, 403)
        self.assertEqual(self.put(client, f'/api/students/s-{self.s2.id}', {'password': PASSWORD}).status_code, 403)
        self.assertEqual(self.put(client, f'/api/teachers/t-{self.teacher_a.id}', {'password': PASSWORD}).status_code, 403)
        self.assertEqual(client.post('/api/teachers', '{}', content_type='application/json').status_code, 403)

    def test_teacher_cannot_touch_other_teachers_students(self):
        client = self.client_for(self.teacher_a.user)
        res = self.post(client, f'/api/students/s-{self.s3.id}/points/add', {'amount': 5})
        self.assertEqual(res.status_code, 404)
        res = self.put(client, f'/api/students/s-{self.s3.id}', {'password': PASSWORD})
        self.assertEqual(res.status_code, 404)
        self.assertEqual(client.delete(f'/api/students/s-{self.s3.id}').status_code, 404)

    def test_teacher_cannot_manage_teachers_or_set_points_directly(self):
        client = self.client_for(self.teacher_a.user)
        self.assertEqual(self.put(client, f'/api/teachers/t-{self.teacher_b.id}', {'firstName': 'X'}).status_code, 403)
        res = self.put(client, f'/api/students/s-{self.s1.id}', {'points': 9999})
        self.assertEqual(res.status_code, 403)

    def test_teacher_cannot_create_student_in_foreign_class(self):
        client = self.client_for(self.teacher_a.user)
        res = self.post(client, '/api/students', {
            'name': 'New Kid', 'email': 'kid@t.com', 'password': PASSWORD,
            'classroomId': f'c-{self.class_b.id}'})
        self.assertEqual(res.status_code, 404)

    def test_only_owner_or_admin_can_share_a_class(self):
        self.class_a.shared_with.add(self.teacher_b)
        res = self.post(self.client_for(self.teacher_b.user), f'/api/classrooms/c-{self.class_a.id}/share',
                        {'teacherEmail': 'ta@t.com'})
        self.assertEqual(res.status_code, 403)

    def test_share_by_email_matches_frontend_contract(self):
        client = self.client_for(self.teacher_a.user)
        res = self.post(client, f'/api/classrooms/c-{self.class_a.id}/share', {'teacherEmail': 'TB@t.com'})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['teacherName'], 'Tom B')
        self.assertTrue(self.class_a.shared_with.filter(id=self.teacher_b.id).exists())
        res = self.post(client, f'/api/classrooms/c-{self.class_a.id}/unshare', {'teacherId': f't-{self.teacher_b.id}'})
        self.assertEqual(res.status_code, 200)
        self.assertFalse(self.class_a.shared_with.filter(id=self.teacher_b.id).exists())

    def test_malformed_ids_return_400_not_500(self):
        client = self.client_for(self.admin)
        self.assertEqual(self.post(client, '/api/students/abc/points/add', {'amount': 1}).status_code, 400)
        self.assertEqual(client.delete('/api/store/orders/xyz').status_code, 400)

    def test_malformed_json_returns_400(self):
        client = self.client_for(self.admin)
        res = client.post('/api/teachers', '{not json', content_type='application/json')
        self.assertEqual(res.status_code, 400)


class PointsTests(ApiTestCase):
    def test_add_points_awards_coins_on_threshold(self):
        res = self.post(self.client_for(self.teacher_a.user), f'/api/students/s-{self.s1.id}/points/add', {'amount': 5.5})
        body = res.json()
        self.assertEqual((body['newPoints'], body['newCoins'], body['coinsEarned']), (30.5, 3, 1))

    def test_subtract_points_removes_coins_and_never_goes_negative(self):
        client = self.client_for(self.teacher_a.user)
        res = self.post(client, f'/api/students/s-{self.s1.id}/points/subtract', {'amount': 6})
        self.assertEqual((res.json()['newPoints'], res.json()['newCoins']), (19.0, 1))
        res = self.post(client, f'/api/students/s-{self.s1.id}/points/subtract', {'amount': 500})
        self.assertEqual(res.status_code, 400)

    def test_invalid_amounts_rejected(self):
        client = self.client_for(self.teacher_a.user)
        for bad in (0, -3, 'abc', None, 'NaN', 10 ** 9):
            res = self.post(client, f'/api/students/s-{self.s1.id}/points/add', {'amount': bad})
            self.assertEqual(res.status_code, 400, bad)


class StudentManagementTests(ApiTestCase):
    def test_password_may_equal_the_email(self):
        client = self.client_for(self.admin)
        res = self.post(client, '/api/students', {
            'name': 'Same Pw', 'email': 'same.pw@t.com', 'password': 'same.pw@t.com', 'classroomId': f'c-{self.class_a.id}'})
        self.assertEqual(res.status_code, 200)
        login = self.post(Client(), '/api/auth/signin', {'email': 'same.pw@t.com', 'password': 'same.pw@t.com'})
        self.assertEqual(login.status_code, 200)
        user = User.objects.get(email='same.pw@t.com')
        self.assertTrue(user.password.startswith('scrypt$'))

    def test_old_pbkdf2_passwords_still_sign_in(self):
        from django.contrib.auth.hashers import make_password
        u = make_user('old@t.com')
        Student.objects.create(user=u)
        u.password = make_password(PASSWORD, hasher='pbkdf2_sha256'); u.save()
        res = self.post(Client(), '/api/auth/signin', {'email': 'old@t.com', 'password': PASSWORD})
        self.assertEqual(res.status_code, 200)
        u.refresh_from_db(); self.assertTrue(u.password.startswith('scrypt$'))

    def test_create_student_validates_password_and_email(self):
        client = self.client_for(self.teacher_a.user)
        base = {'name': 'New Kid', 'email': 'kid@t.com', 'classroomId': f'c-{self.class_a.id}'}
        self.assertEqual(self.post(client, '/api/students', {**base, 'password': 'password123'}).status_code, 400)
        self.assertEqual(self.post(client, '/api/students', {**base, 'password': ''}).status_code, 400)
        self.assertEqual(self.post(client, '/api/students', {**base, 'email': 'nope', 'password': PASSWORD}).status_code, 400)
        res = self.post(client, '/api/students', {**base, 'password': PASSWORD})
        self.assertEqual(res.status_code, 200)
        student = Student.objects.get(user__email='kid@t.com')
        self.assertTrue(self.class_a.students.filter(id=student.id).exists())
        self.assertEqual(self.post(client, '/api/students', {**base, 'password': PASSWORD}).status_code, 400)

    def test_student_must_be_given_a_classroom(self):
        res = self.post(self.client_for(self.admin), '/api/students', {
            'name': 'No Class', 'email': 'nc@t.com', 'password': PASSWORD})
        self.assertEqual(res.status_code, 400)

    def test_delete_student_removes_account(self):
        res = self.client_for(self.teacher_a.user).delete(f'/api/students/s-{self.s2.id}')
        self.assertEqual(res.status_code, 200)
        self.assertFalse(User.objects.filter(email='s2@t.com').exists())

    def test_admin_can_set_points_directly(self):
        res = self.put(self.client_for(self.admin), f'/api/students/s-{self.s1.id}', {'points': 40, 'coins': 4})
        self.assertEqual(res.status_code, 200)
        self.s1.refresh_from_db()
        self.assertEqual((self.s1.points, self.s1.coins), (Decimal('40.0'), 4))

    def test_cannot_delete_yourself_or_a_superuser_via_teacher_api(self):
        admin_teacher = Teacher.objects.create(user=self.admin)
        res = self.client_for(self.admin).delete(f'/api/teachers/t-{admin_teacher.id}')
        self.assertEqual(res.status_code, 403)
        self.assertTrue(User.objects.filter(id=self.admin.id).exists())


class ChatTests(ApiTestCase):
    def test_sender_is_always_the_signed_in_user(self):
        client = self.client_for(self.s1.user)
        res = self.post(client, '/api/messages', {
            'classroomId': f'c-{self.class_a.id}', 'body': 'hello', 'senderId': f'u-{self.teacher_a.user.id}'})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(ChatMessage.objects.get().sender_id, self.s1.user.id)

    def test_cannot_read_or_post_in_foreign_class(self):
        client = self.client_for(self.s1.user)
        self.assertEqual(client.get(f'/api/messages?classroomId=c-{self.class_b.id}').status_code, 404)
        res = self.post(client, '/api/messages', {'classroomId': f'c-{self.class_b.id}', 'body': 'hi'})
        self.assertEqual(res.status_code, 404)

    def test_message_delete_permissions(self):
        mine = ChatMessage.objects.create(classroom=self.class_a, sender=self.s1.user, body='mine')
        theirs = ChatMessage.objects.create(classroom=self.class_a, sender=self.s2.user, body='theirs')
        student = self.client_for(self.s1.user)
        self.assertEqual(student.delete(f'/api/messages/m-{theirs.id}').status_code, 403)
        self.assertEqual(student.delete(f'/api/messages/m-{mine.id}').status_code, 200)
        self.assertEqual(student.delete(f'/api/messages/m-{mine.id}').status_code, 404)
        # another class's teacher cannot touch it; the class teacher can
        self.assertEqual(self.client_for(self.teacher_b.user).delete(f'/api/messages/m-{theirs.id}').status_code, 404)
        self.assertEqual(self.client_for(self.teacher_a.user).delete(f'/api/messages/m-{theirs.id}').status_code, 200)
        self.assertFalse(ChatMessage.objects.exists())

    def test_classroom_is_required(self):
        res = self.post(self.client_for(self.s1.user), '/api/messages', {'body': 'hi'})
        self.assertEqual(res.status_code, 400)

    def test_empty_and_oversized_messages_rejected(self):
        client = self.client_for(self.s1.user)
        for body in ('   ', 'x' * 2001):
            res = self.post(client, '/api/messages', {'classroomId': f'c-{self.class_a.id}', 'body': body})
            self.assertEqual(res.status_code, 400)


class AttendanceTests(ApiTestCase):
    def mark(self, client, **kw):
        payload = {'classroomId': f'c-{self.class_a.id}', 'studentId': f's-{self.s1.id}',
                   'date': '2026-10-01', 'status': 'present'}
        payload.update(kw)
        return self.post(client, '/api/attendance', payload)

    def test_mark_update_and_clear(self):
        client = self.client_for(self.teacher_a.user)
        self.assertEqual(self.mark(client).status_code, 200)
        self.assertEqual(self.mark(client, status='absent', note='sick').status_code, 200)
        record = Attendance.objects.get()
        self.assertEqual((record.status, record.note, record.marked_by), ('absent', 'sick', 'Tara A'))
        self.assertEqual(self.mark(client, status='unmarked').json()['action'], 'deleted')
        self.assertEqual(Attendance.objects.count(), 0)

    def test_validation(self):
        client = self.client_for(self.teacher_a.user)
        self.assertEqual(self.mark(client, status='teleported').status_code, 400)
        self.assertEqual(self.mark(client, date='2026-02-31').status_code, 400)
        self.assertEqual(self.mark(client, date='').status_code, 400)
        self.assertEqual(self.mark(client, studentId=f's-{self.s3.id}').status_code, 400)  # not enrolled

    def test_students_cannot_mark_and_only_read_own(self):
        Attendance.objects.create(classroom=self.class_a, student=self.s1, date='2026-10-01')
        Attendance.objects.create(classroom=self.class_a, student=self.s2, date='2026-10-01')
        client = self.client_for(self.s1.user)
        self.assertEqual(self.mark(client).status_code, 403)
        rows = client.get('/api/attendance').json()['attendance']
        self.assertEqual([r['studentId'] for r in rows], [f's-{self.s1.id}'])

    def test_bulk_skips_students_outside_the_class(self):
        client = self.client_for(self.teacher_a.user)
        res = self.post(client, '/api/attendance/bulk', {
            'classroomId': f'c-{self.class_a.id}', 'date': '2026-10-01', 'status': 'present',
            'studentIds': [f's-{self.s1.id}', f's-{self.s2.id}', f's-{self.s3.id}', 'bogus']})
        self.assertEqual((res.json()['count'], res.json()['skipped']), (2, 2))

    def test_clear_day_is_scoped_to_one_classroom(self):
        Attendance.objects.create(classroom=self.class_a, student=self.s1, date='2026-10-01')
        Attendance.objects.create(classroom=self.class_b, student=self.s3, date='2026-10-01')
        client = self.client_for(self.teacher_a.user)
        res = client.delete(f'/api/attendance/day?classroomId=c-{self.class_a.id}&date=2026-10-01')
        self.assertEqual(res.json()['deleted'], 1)
        self.assertEqual(Attendance.objects.count(), 1)
        self.assertEqual(client.delete('/api/attendance/day?date=2026-10-01').status_code, 400)


class StoreTests(ApiTestCase):
    def buy(self, client, **kw):
        return self.post(client, '/api/store/purchase', {'productId': f'p-{self.product.id}', **kw})

    def test_purchase_deducts_coins_and_stock(self):
        res = self.buy(self.client_for(self.s1.user))
        self.assertEqual(res.status_code, 200)
        self.s1.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual((self.s1.coins, self.product.stock), (0, 2))
        self.assertEqual(StoreOrder.objects.get().status, 'pending')

    def test_cannot_spend_someone_elses_coins(self):
        res = self.buy(self.client_for(self.s2.user), studentId=f's-{self.s1.id}')
        self.assertEqual(res.status_code, 403)
        self.s1.refresh_from_db()
        self.assertEqual(self.s1.coins, 2)

    def test_teachers_and_admins_cannot_purchase(self):
        for user in (self.teacher_a.user, self.admin):
            self.assertEqual(self.buy(self.client_for(user)).status_code, 403)

    def test_insufficient_coins_stock_and_availability(self):
        self.assertEqual(self.buy(self.client_for(self.s2.user)).status_code, 400)  # 0 coins
        self.s1.coins = 10
        self.s1.save()
        self.product.stock = 0
        self.product.save()
        self.assertEqual(self.buy(self.client_for(self.s1.user)).status_code, 400)
        self.product.stock, self.product.is_available = 5, False
        self.product.save()
        self.assertEqual(self.buy(self.client_for(self.s1.user)).status_code, 400)

    def test_student_cancel_refunds_once_and_only_pending(self):
        client = self.client_for(self.s1.user)
        order_id = self.buy(client).json()['orderId']
        res = client.delete(f'/api/store/orders/{order_id}')
        self.assertEqual(res.status_code, 200)
        self.s1.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual((self.s1.coins, self.product.stock), (2, 3))

        order_id = self.buy(client).json()['orderId']
        StoreOrder.objects.filter(id=int(order_id[4:])).update(status='approved')
        self.assertEqual(client.delete(f'/api/store/orders/{order_id}').status_code, 403)

    def test_student_cannot_cancel_other_students_order(self):
        order_id = self.buy(self.client_for(self.s1.user)).json()['orderId']
        self.assertEqual(self.client_for(self.s2.user).delete(f'/api/store/orders/{order_id}').status_code, 404)

    def test_admin_reject_refunds_exactly_once_and_cannot_be_revived(self):
        order_id = self.buy(self.client_for(self.s1.user)).json()['orderId']
        admin = self.client_for(self.admin)
        res = self.put(admin, f'/api/store/orders/{order_id}/status', {'status': 'rejected', 'rejectionReason': 'no'})
        self.assertEqual(res.status_code, 200)
        self.s1.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual((self.s1.coins, self.product.stock), (2, 3))
        for status in ('approved', 'rejected'):
            self.assertEqual(self.put(admin, f'/api/store/orders/{order_id}/status', {'status': status}).status_code, 400)
        self.s1.refresh_from_db()
        self.assertEqual(self.s1.coins, 2)

    def test_delivered_orders_cannot_be_rejected_for_a_refund(self):
        order_id = self.buy(self.client_for(self.s1.user)).json()['orderId']
        admin = self.client_for(self.admin)
        self.put(admin, f'/api/store/orders/{order_id}/status', {'status': 'delivered'})
        res = self.put(admin, f'/api/store/orders/{order_id}/status', {'status': 'rejected'})
        self.assertEqual(res.status_code, 400)

    def test_only_admin_changes_order_status(self):
        order_id = self.buy(self.client_for(self.s1.user)).json()['orderId']
        for user in (self.s1.user, self.teacher_a.user):
            res = self.put(self.client_for(user), f'/api/store/orders/{order_id}/status', {'status': 'approved'})
            self.assertEqual(res.status_code, 403)

    def test_product_management_is_admin_only_and_validated(self):
        payload = {'name': 'Cap', 'priceCoins': 3, 'stock': 4}
        self.assertEqual(self.post(self.client_for(self.teacher_a.user), '/api/store/products', payload).status_code, 403)
        admin = self.client_for(self.admin)
        self.assertEqual(self.post(admin, '/api/store/products', {**payload, 'priceCoins': 0}).status_code, 400)
        self.assertEqual(self.post(admin, '/api/store/products', {**payload, 'imageUrl': 'javascript:alert(1)'}).status_code, 400)
        self.assertEqual(self.post(admin, '/api/store/products', payload).status_code, 200)

    def test_deleting_product_with_orders_only_hides_it(self):
        self.buy(self.client_for(self.s1.user))
        res = self.client_for(self.admin).delete(f'/api/store/products/p-{self.product.id}')
        self.assertEqual(res.json()['action'], 'deactivated')
        self.assertTrue(Product.objects.filter(id=self.product.id, is_available=False).exists())

    def test_students_only_see_available_products_and_own_orders(self):
        hidden = Product.objects.create(name='Hidden', price_coins=1, stock=1, is_available=False)
        self.buy(self.client_for(self.s1.user))
        data = self.client_for(self.s2.user).get('/api/app-data').json()
        self.assertNotIn(f'p-{hidden.id}', {p['id'] for p in data['products']})
        self.assertEqual(data['orders'], [])

    def test_upload_checks_extension_size_and_content(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        admin = self.client_for(self.admin)
        svg = SimpleUploadedFile('x.svg', b'<svg onload=alert(1)>', content_type='image/svg+xml')
        self.assertEqual(admin.post('/api/store/upload', {'image': svg}).status_code, 400)
        fake = SimpleUploadedFile('x.png', b'<html>not an image</html>', content_type='image/png')
        self.assertEqual(admin.post('/api/store/upload', {'image': fake}).status_code, 400)
        real = SimpleUploadedFile('x.png', b'\x89PNG\r\n\x1a\n' + b'0' * 50, content_type='image/png')
        with self.settings(MEDIA_ROOT=self._tmpdir()):
            import os
            os.makedirs(os.path.join(self._tmpdir(), 'products'), exist_ok=True)
            res = admin.post('/api/store/upload', {'image': real})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()['url'].startswith('/uploads/products/'))
        self.assertEqual(self.client_for(self.s1.user).post('/api/store/upload', {'image': real}).status_code, 403)

    def test_uploaded_image_is_stored_in_database_and_served_to_students(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        admin = self.client_for(self.admin)
        png = SimpleUploadedFile('x.png', b'\x89PNG\r\n\x1a\n' + b'1' * 50, content_type='image/png')
        url = admin.post('/api/store/upload', {'image': png}).json()['url']
        product = Product.objects.create(name='Pic', price_coins=1, stock=1, image_url=url)
        with self.settings(MEDIA_ROOT=self._tmpdir()):  # no file on disk at all
            res = self.client_for(self.s1.user).get(url)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res['Content-Type'], 'image/png')
        self.assertTrue(res.content.startswith(b'\x89PNG'))
        # removing the reward removes the now-unused picture
        self.assertEqual(admin.delete(f'/api/store/products/p-{product.id}').status_code, 200)
        self.assertEqual(admin.get(url).status_code, 404)

    def _tmpdir(self):
        import tempfile
        if not hasattr(self, '_tmp'):
            self._tmp = tempfile.mkdtemp()
        return self._tmp


class HomeworkTests(ApiTestCase):
    def test_homework_lifecycle_and_permissions(self):
        client = self.client_for(self.teacher_a.user)
        res = self.post(client, '/api/homework', {
            'classroomId': f'c-{self.class_a.id}', 'title': 'Read ch. 1', 'dueDate': '2026-11-01',
            'createdById': 't-999'})
        self.assertEqual(res.status_code, 200)
        homework_id = res.json()['homeworkId']

        self.assertEqual(self.post(client, '/api/homework', {
            'classroomId': f'c-{self.class_b.id}', 'title': 'x'}).status_code, 404)
        self.assertEqual(self.post(client, '/api/homework', {
            'classroomId': f'c-{self.class_a.id}', 'title': 'x', 'dueDate': 'tomorrow'}).status_code, 400)
        self.assertEqual(self.client_for(self.s1.user).delete(f'/api/homework/{homework_id}').status_code, 403)
        self.assertEqual(self.client_for(self.teacher_b.user).delete(f'/api/homework/{homework_id}').status_code, 404)
        self.assertEqual(client.delete(f'/api/homework/{homework_id}').status_code, 200)


class HealthAndSpaTests(ApiTestCase):
    def test_health_is_public(self):
        res = Client().get('/api/health')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {'status': 'ok'})

    def test_spa_without_build_gives_clear_503(self):
        res = Client().get('/')
        self.assertIn(res.status_code, (200, 503))


class SecurityHeaderTests(TestCase):
    def test_extra_security_headers(self):
        res = Client().get('/api/health')
        self.assertIn('camera=(self)', res['Permissions-Policy'])
        self.assertEqual(res['Cross-Origin-Resource-Policy'], 'same-origin')
        self.assertEqual(res['X-Frame-Options'], 'DENY')

    def test_production_csp_blocks_inline_scripts(self):
        from core.middleware import CSP
        self.assertIn("script-src 'self';", CSP)
        self.assertIn("frame-ancestors 'none'", CSP)
        self.assertIn("object-src 'none'", CSP)


# ===========================================================================
# Branch managers
# ===========================================================================

class ManagerTests(ApiTestCase):
    """Two branches: Bordj Kiffan (class_a) and Oran (class_b)."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from .models import Manager
        cls.class_a.branch = 'Bordj Kiffan'
        cls.class_a.save()
        cls.class_b.branch = 'Oran'
        cls.class_b.save()
        cls.bk_manager = Manager.objects.create(user=make_user('bk@t.com', 'Bea', 'Kiffan'), branch='Bordj Kiffan')
        cls.or_manager = Manager.objects.create(user=make_user('or@t.com', 'Omar', 'Oran'), branch='Oran')

    def app_data(self, user):
        return self.client_for(user).get('/api/app-data').json()

    # -- who they are -----------------------------------------------------
    def test_manager_signs_in_with_role_and_branch(self):
        client = Client()
        res = self.post(client, '/api/auth/signin', {'email': 'bk@t.com', 'password': PASSWORD}).json()
        self.assertEqual(res['user']['role'], 'manager')
        self.assertEqual(res['user']['branch'], 'Bordj Kiffan')

    # -- what they see ----------------------------------------------------
    def test_manager_only_sees_their_own_branch(self):
        data = self.app_data(self.bk_manager.user)
        self.assertEqual({c['name'] for c in data['classrooms']}, {'Class A'})
        self.assertEqual({s['user']['firstName'] for s in data['students']}, {'Sam', 'Sue'})
        self.assertEqual({t['user']['firstName'] for t in data['teachers']}, {'Tara'})
        # no other branch's people leak through the generic user list either
        emails = {u.get('email') for u in data['users']}
        self.assertNotIn('s3@t.com', emails)
        self.assertNotIn('tb@t.com', emails)
        # managers never receive the manager list or the rewards store
        self.assertEqual(data['managers'], [])
        self.assertEqual(data['orders'], [])
        self.assertEqual(data['products'], [])

    def test_each_manager_gets_a_different_view(self):
        data = self.app_data(self.or_manager.user)
        self.assertEqual({s['user']['firstName'] for s in data['students']}, {'Sid'})

    def test_manager_branch_filter_ignores_classes_without_a_branch(self):
        Classroom.objects.create(name='Unassigned', teacher=self.teacher_a, branch='')
        data = self.app_data(self.bk_manager.user)
        self.assertNotIn('Unassigned', {c['name'] for c in data['classrooms']})

    def test_admin_sees_managers(self):
        data = self.app_data(self.admin)
        self.assertEqual({m['branch'] for m in data['managers']}, {'Bordj Kiffan', 'Oran'})

    # -- what they can do in their branch ---------------------------------
    def test_manager_can_award_points_in_branch(self):
        res = self.post(self.client_for(self.bk_manager.user), f'/api/students/s-{self.s1.id}/points/add', {'amount': 5})
        self.assertEqual(res.status_code, 200)
        self.s1.refresh_from_db()
        self.assertEqual(self.s1.points, Decimal('30'))

    def test_manager_can_add_student_to_branch_class(self):
        res = self.post(self.client_for(self.bk_manager.user), '/api/students', {
            'name': 'New Kid', 'email': 'new@t.com', 'password': PASSWORD, 'classroomId': f'c-{self.class_a.id}',
        })
        self.assertEqual(res.status_code, 200, res.content)

    def test_manager_can_mark_attendance_and_post_homework_in_branch(self):
        client = self.client_for(self.bk_manager.user)
        res = self.post(client, '/api/attendance', {
            'classroomId': f'c-{self.class_a.id}', 'studentId': f's-{self.s1.id}',
            'date': '2026-10-31', 'status': 'present',
        })
        self.assertEqual(res.status_code, 200, res.content)
        res = self.post(client, '/api/homework', {'classroomId': f'c-{self.class_a.id}', 'title': 'Read'})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(Attendance.objects.count(), 1)

    # -- what they can NOT do in another branch ---------------------------
    def test_manager_cannot_touch_other_branch_students(self):
        client = self.client_for(self.bk_manager.user)
        sid = f's-{self.s3.id}'
        self.assertEqual(self.post(client, f'/api/students/{sid}/points/add', {'amount': 5}).status_code, 404)
        self.assertEqual(self.post(client, f'/api/students/{sid}/points/subtract', {'amount': 1}).status_code, 404)
        self.assertEqual(self.put(client, f'/api/students/{sid}', {'name': 'Hacked'}).status_code, 404)
        self.assertEqual(client.delete(f'/api/students/{sid}').status_code, 404)
        self.assertTrue(Student.objects.filter(id=self.s3.id).exists())

    def test_manager_cannot_add_student_to_other_branch_class(self):
        res = self.post(self.client_for(self.bk_manager.user), '/api/students', {
            'name': 'X', 'email': 'x@t.com', 'password': PASSWORD, 'classroomId': f'c-{self.class_b.id}',
        })
        self.assertEqual(res.status_code, 404)

    def test_manager_cannot_move_student_into_other_branch(self):
        res = self.put(self.client_for(self.bk_manager.user), f'/api/students/s-{self.s1.id}',
                       {'classroomId': f'c-{self.class_b.id}'})
        self.assertEqual(res.status_code, 404)
        self.assertTrue(self.class_a.students.filter(id=self.s1.id).exists())

    def test_manager_cannot_use_other_branch_classroom_features(self):
        client = self.client_for(self.bk_manager.user)
        cid = f'c-{self.class_b.id}'
        self.assertEqual(self.post(client, '/api/homework', {'classroomId': cid, 'title': 'x'}).status_code, 404)
        self.assertEqual(self.post(client, '/api/messages', {'classroomId': cid, 'body': 'hi'}).status_code, 404)
        self.assertEqual(client.get(f'/api/messages?classroomId={cid}').status_code, 404)
        self.assertEqual(self.put(client, f'/api/classrooms/{cid}', {'name': 'x'}).status_code, 404)
        self.assertEqual(client.delete(f'/api/classrooms/{cid}').status_code, 404)
        self.assertEqual(self.post(client, '/api/attendance/bulk', {
            'classroomId': cid, 'date': '2026-10-31', 'status': 'present', 'studentIds': [f's-{self.s3.id}'],
        }).status_code, 404)

    def test_manager_cannot_set_points_or_coins_directly(self):
        res = self.put(self.client_for(self.bk_manager.user), f'/api/students/s-{self.s1.id}', {'points': 999})
        self.assertEqual(res.status_code, 403)

    # -- classes ----------------------------------------------------------
    def test_class_created_by_manager_is_forced_into_their_branch(self):
        res = self.post(self.client_for(self.bk_manager.user), '/api/classrooms', {
            'name': 'Sneaky', 'branch': 'Oran', 'specialty': 'SE1', 'teacherId': f't-{self.teacher_a.id}',
        })
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(Classroom.objects.get(name='Sneaky').branch, 'Bordj Kiffan')

    def test_manager_cannot_assign_teacher_from_another_branch(self):
        res = self.post(self.client_for(self.bk_manager.user), '/api/classrooms', {
            'name': 'X', 'teacherId': f't-{self.teacher_b.id}',
        })
        self.assertEqual(res.status_code, 404)

    def test_manager_cannot_move_class_to_another_branch(self):
        res = self.put(self.client_for(self.bk_manager.user), f'/api/classrooms/c-{self.class_a.id}', {'branch': 'Oran'})
        self.assertEqual(res.status_code, 403)
        self.class_a.refresh_from_db()
        self.assertEqual(self.class_a.branch, 'Bordj Kiffan')

    def test_manager_can_edit_and_delete_class_they_do_not_own(self):
        client = self.client_for(self.bk_manager.user)
        cid = f'c-{self.class_a.id}'
        self.assertEqual(self.put(client, f'/api/classrooms/{cid}', {'name': 'Renamed'}).status_code, 200)
        self.assertEqual(client.delete(f'/api/classrooms/{cid}').status_code, 200)

    # -- teachers ---------------------------------------------------------
    def test_manager_creates_teacher_with_starter_class_in_branch(self):
        client = self.client_for(self.bk_manager.user)
        res = self.post(client, '/api/teachers', {
            'firstName': 'Nora', 'email': 'nora@t.com', 'password': PASSWORD, 'classroomName': 'Nora Class',
        })
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(Classroom.objects.get(name='Nora Class').branch, 'Bordj Kiffan')
        names = {t['user']['firstName'] for t in self.app_data(self.bk_manager.user)['teachers']}
        self.assertIn('Nora', names)
        # ...and that teacher is invisible to the other branch's manager
        names = {t['user']['firstName'] for t in self.app_data(self.or_manager.user)['teachers']}
        self.assertNotIn('Nora', names)

    def test_manager_can_edit_own_branch_teacher_but_not_others(self):
        client = self.client_for(self.bk_manager.user)
        self.assertEqual(self.put(client, f'/api/teachers/t-{self.teacher_a.id}', {'firstName': 'Tara2'}).status_code, 200)
        self.assertEqual(self.put(client, f'/api/teachers/t-{self.teacher_b.id}', {'firstName': 'No'}).status_code, 404)
        self.assertEqual(client.delete(f'/api/teachers/t-{self.teacher_b.id}').status_code, 404)

    def test_manager_cannot_delete_teacher_who_also_owns_classes_elsewhere(self):
        Classroom.objects.create(name='Tara in Oran', teacher=self.teacher_a, branch='Oran')
        res = self.client_for(self.bk_manager.user).delete(f'/api/teachers/t-{self.teacher_a.id}')
        self.assertEqual(res.status_code, 403)
        self.assertTrue(Teacher.objects.filter(id=self.teacher_a.id).exists())

    # -- admin-only things ------------------------------------------------
    def test_manager_cannot_manage_managers(self):
        client = self.client_for(self.bk_manager.user)
        self.assertEqual(self.post(client, '/api/managers', {
            'firstName': 'Evil', 'email': 'evil@t.com', 'password': PASSWORD, 'branch': 'Oran',
        }).status_code, 403)
        self.assertEqual(client.delete(f'/api/managers/mg-{self.or_manager.id}').status_code, 403)

    def test_teacher_and_student_cannot_manage_managers(self):
        for user in (self.teacher_a.user, self.s1.user):
            self.assertEqual(self.post(self.client_for(user), '/api/managers', {
                'firstName': 'E', 'email': 'e@t.com', 'password': PASSWORD, 'branch': 'Oran',
            }).status_code, 403)

    def test_admin_manager_crud(self):
        from .models import Manager
        client = self.client_for(self.admin)
        res = self.post(client, '/api/managers', {
            'firstName': 'Rim', 'lastName': 'R', 'email': 'rim@t.com', 'password': PASSWORD, 'branch': 'Rouissou',
        })
        self.assertEqual(res.status_code, 200, res.content)
        mid = res.json()['managerId']
        # invalid branch / duplicate email are rejected
        self.assertEqual(self.post(client, '/api/managers', {
            'firstName': 'X', 'email': 'x2@t.com', 'password': PASSWORD, 'branch': 'Mars',
        }).status_code, 400)
        self.assertEqual(self.post(client, '/api/managers', {
            'firstName': 'X', 'email': 'rim@t.com', 'password': PASSWORD, 'branch': 'Oran',
        }).status_code, 400)
        # move to another branch
        self.assertEqual(self.put(client, f'/api/managers/{mid}', {'branch': 'Online'}).status_code, 200)
        self.assertEqual(Manager.objects.get(user__email='rim@t.com').branch, 'Online')
        # delete removes the whole account
        self.assertEqual(client.delete(f'/api/managers/{mid}').status_code, 200)
        self.assertFalse(User.objects.filter(email='rim@t.com').exists())

    def test_chat_messages_from_manager_are_labelled(self):
        client = self.client_for(self.bk_manager.user)
        res = self.post(client, '/api/messages', {'classroomId': f'c-{self.class_a.id}', 'body': 'Welcome'}).json()
        self.assertEqual(res['message']['senderRole'], 'manager')
        again = self.client_for(self.teacher_a.user).get('/api/app-data').json()
        self.assertEqual(again['messages'][-1]['senderRole'], 'manager')


class BranchShopTests(ApiTestCase):
    """Bordj Kiffan (class_a: Sam 25 pts, Sue 0) and Oran (class_b: Sid, given 40 pts)."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.class_a.branch = 'Bordj Kiffan'
        cls.class_a.save()
        cls.class_b.branch = 'Oran'
        cls.class_b.save()
        cls.s3.points = Decimal('40')
        cls.s3.save()
        cls.s1.coins = 10
        cls.s1.save()
        cls.s3.coins = 10
        cls.s3.save()
        cls.bk = Manager.objects.create(user=make_user('bk@t.com', 'Bea', 'Kiffan'), branch='Bordj Kiffan')
        cls.oran = Manager.objects.create(user=make_user('or@t.com', 'Omar', 'Oran'), branch='Oran')
        cls.bk_product = Product.objects.create(name='BK Mug', price_coins=2, stock=5, branch='Bordj Kiffan')
        cls.or_product = Product.objects.create(name='Oran Cap', price_coins=2, stock=5, branch='Oran')
        cls.shared = cls.product  # 'Pen', sold everywhere (branch '')

    def names(self, res, key='products'):
        return {p['name'] for p in res.json()[key]}

    # -- ranks ----------------------------------------------------------------
    def test_student_gets_local_and_global_rank(self):
        rank = self.client_for(self.s1.user).get('/api/app-data').json()['rank']
        self.assertEqual(rank, {'branch': 'Bordj Kiffan', 'local': 1, 'global': 2})
        rank = self.client_for(self.s2.user).get('/api/app-data').json()['rank']
        self.assertEqual((rank['local'], rank['global']), (2, 3))

    def test_tied_points_share_a_rank(self):
        self.s2.points = self.s1.points
        self.s2.save()
        for s in (self.s1, self.s2):
            rank = self.client_for(s.user).get('/api/app-data').json()['rank']
            self.assertEqual((rank['local'], rank['global']), (1, 2))

    def test_only_students_get_a_rank(self):
        self.assertIsNone(self.client_for(self.admin).get('/api/app-data').json()['rank'])

    # -- one shop per branch --------------------------------------------------
    def test_each_manager_only_sees_their_own_shop(self):
        self.assertEqual(self.names(self.client_for(self.bk.user).get('/api/store/products')), {'BK Mug'})
        self.assertEqual(self.names(self.client_for(self.oran.user).get('/api/app-data')), {'Oran Cap'})
        self.assertEqual(self.names(self.client_for(self.admin).get('/api/store/products')), {'Pen', 'BK Mug', 'Oran Cap'})

    def test_students_only_see_their_branch_shop_plus_shared(self):
        self.assertEqual(self.names(self.client_for(self.s1.user).get('/api/app-data')), {'Pen', 'BK Mug'})
        self.assertEqual(self.names(self.client_for(self.s3.user).get('/api/store/products')), {'Pen', 'Oran Cap'})

    def test_student_cannot_buy_from_another_branch_shop(self):
        res = self.post(self.client_for(self.s1.user), '/api/store/purchase', {'productId': f'p-{self.or_product.id}'})
        self.assertEqual(res.status_code, 404)
        self.s1.refresh_from_db()
        self.assertEqual(self.s1.coins, 10)

    def test_manager_adds_to_own_shop_only_whatever_branch_is_sent(self):
        res = self.post(self.client_for(self.bk.user), '/api/store/products',
                        {'name': 'Pencil', 'priceCoins': 1, 'stock': 1, 'branch': 'Oran'})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['product']['branch'], 'Bordj Kiffan')

    def test_manager_cannot_edit_or_delete_another_shop(self):
        client = self.client_for(self.bk.user)
        self.assertEqual(self.put(client, f'/api/store/products/p-{self.or_product.id}', {'stock': 99}).status_code, 404)
        self.assertEqual(client.delete(f'/api/store/products/p-{self.or_product.id}').status_code, 404)
        self.assertEqual(client.delete(f'/api/store/products/p-{self.shared.id}').status_code, 404)  # shared = admin's
        self.assertTrue(Product.objects.filter(id=self.or_product.id).exists())

    def test_manager_can_remove_their_own_product(self):
        res = self.client_for(self.bk.user).delete(f'/api/store/products/p-{self.bk_product.id}')
        self.assertEqual(res.status_code, 200)
        self.assertFalse(Product.objects.filter(id=self.bk_product.id).exists())

    def test_manager_cannot_move_a_product_to_another_branch(self):
        self.put(self.client_for(self.bk.user), f'/api/store/products/p-{self.bk_product.id}', {'branch': 'Oran'})
        self.bk_product.refresh_from_db()
        self.assertEqual(self.bk_product.branch, 'Bordj Kiffan')

    def test_admin_chooses_the_branch_and_rejects_unknown_ones(self):
        client = self.client_for(self.admin)
        ok = self.post(client, '/api/store/products', {'name': 'Oran Pin', 'priceCoins': 1, 'branch': 'Oran'})
        self.assertEqual(ok.json()['product']['branch'], 'Oran')
        bad = self.post(client, '/api/store/products', {'name': 'X', 'priceCoins': 1, 'branch': 'Mars'})
        self.assertEqual(bad.status_code, 400)

    def test_students_and_teachers_cannot_manage_products(self):
        for user in (self.s1.user, self.teacher_a.user):
            self.assertEqual(self.post(self.client_for(user), '/api/store/products', {'name': 'x'}).status_code, 403)

    # -- orders + QR vouchers -------------------------------------------------
    def order_for(self, student, product, approve=True):
        res = self.post(self.client_for(student.user), '/api/store/purchase', {'productId': f'p-{product.id}'})
        self.assertEqual(res.status_code, 200, res.content)
        order = StoreOrder.objects.get(id=res.json()['rawOrderId'])
        if approve:
            self.assertEqual(
                self.put(self.client_for(self.admin), f'/api/store/orders/ord-{order.id}/status', {'status': 'approved'}).status_code, 200)
            order.refresh_from_db()
        return order

    def test_order_belongs_to_the_students_branch(self):
        order = self.order_for(self.s1, self.shared, approve=False)  # shared reward, Bordj Kiffan student
        self.assertEqual(order.branch, 'Bordj Kiffan')
        self.assertEqual(len(self.client_for(self.bk.user).get('/api/store/orders').json()['orders']), 1)
        self.assertEqual(self.client_for(self.oran.user).get('/api/store/orders').json()['orders'], [])

    def test_voucher_only_exists_once_approved_and_only_the_owner_sees_it(self):
        order = self.order_for(self.s1, self.bk_product, approve=False)
        self.assertIsNone(self.client_for(self.s1.user).get('/api/app-data').json()['orders'][0]['voucherCode'])
        self.put(self.client_for(self.bk.user), f'/api/store/orders/ord-{order.id}/status', {'status': 'approved'})
        code = self.client_for(self.s1.user).get('/api/app-data').json()['orders'][0]['voucherCode']
        self.assertTrue(code and len(code) >= 16)
        self.assertEqual(self.client_for(self.s2.user).get('/api/app-data').json()['orders'], [])

    def test_other_branch_manager_cannot_approve_or_remove_an_order(self):
        order = self.order_for(self.s1, self.bk_product, approve=False)
        client = self.client_for(self.oran.user)
        self.assertEqual(self.put(client, f'/api/store/orders/ord-{order.id}/status', {'status': 'approved'}).status_code, 404)
        self.assertEqual(client.delete(f'/api/store/orders/ord-{order.id}').status_code, 404)

    def test_scan_and_confirm_flow(self):
        order = self.order_for(self.s1, self.bk_product)
        client = self.client_for(self.bk.user)
        look = self.post(client, '/api/store/voucher/lookup', {'code': f'snai3i:voucher:{order.voucher_code}'})
        self.assertEqual(look.status_code, 200)
        info = look.json()['order']
        self.assertEqual((info['productName'], info['studentName'], info['canRedeem']), ('BK Mug', 'Sam User', True))
        done = self.post(client, '/api/store/voucher/redeem', {'code': order.voucher_code})
        self.assertEqual(done.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.status, 'delivered')
        self.assertEqual(order.redeemed_by_id, self.bk.user_id)
        self.assertIsNotNone(order.redeemed_at)

    def test_voucher_cannot_be_used_twice(self):
        order = self.order_for(self.s1, self.bk_product)
        client = self.client_for(self.bk.user)
        self.assertEqual(self.post(client, '/api/store/voucher/redeem', {'code': order.voucher_code}).status_code, 200)
        again = self.post(client, '/api/store/voucher/redeem', {'code': order.voucher_code})
        self.assertEqual(again.status_code, 400)
        self.assertIn('already used', again.json()['error'])

    def test_voucher_is_refused_by_another_branch_but_admin_can_use_it(self):
        order = self.order_for(self.s1, self.bk_product)
        wrong = self.post(self.client_for(self.oran.user), '/api/store/voucher/redeem', {'code': order.voucher_code})
        self.assertEqual(wrong.status_code, 403)
        self.assertIn('another branch', wrong.json()['error'])
        order.refresh_from_db()
        self.assertEqual(order.status, 'approved')
        self.assertEqual(self.post(self.client_for(self.admin), '/api/store/voucher/redeem', {'code': order.voucher_code}).status_code, 200)

    def test_pending_rejected_or_unknown_vouchers_cannot_be_redeemed(self):
        client = self.client_for(self.bk.user)
        order = self.order_for(self.s1, self.bk_product)
        code = order.voucher_code
        self.put(self.client_for(self.admin), f'/api/store/orders/ord-{order.id}/status', {'status': 'rejected'})
        res = self.post(client, '/api/store/voucher/redeem', {'code': code})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(self.post(client, '/api/store/voucher/redeem', {'code': 'A' * 24}).status_code, 404)
        self.assertEqual(self.post(client, '/api/store/voucher/redeem', {'code': 'nope'}).status_code, 400)

    def test_students_and_teachers_cannot_scan(self):
        order = self.order_for(self.s1, self.bk_product)
        for user in (self.s1.user, self.teacher_a.user):
            res = self.post(self.client_for(user), '/api/store/voucher/redeem', {'code': order.voucher_code})
            self.assertEqual(res.status_code, 403)


class ClassroomReassignTests(ApiTestCase):
    """The 'edit teacher' window moves classrooms between teachers with PUT /api/classrooms/<id>."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.class_a.branch = 'Bordj Kiffan'
        cls.class_a.save()
        cls.class_b.branch = 'Oran'
        cls.class_b.save()
        cls.teacher_c = Teacher.objects.create(user=make_user('tc@t.com', 'Tina', 'C'))
        Classroom.objects.create(name='Class C', teacher=cls.teacher_c, branch='Bordj Kiffan')
        cls.bk = Manager.objects.create(user=make_user('bk@t.com', 'Bea', 'Kiffan'), branch='Bordj Kiffan')

    def move(self, user, classroom, teacher):
        return self.put(self.client_for(user), f'/api/classrooms/c-{classroom.id}', {'teacherId': f't-{teacher.id}'})

    def test_admin_moves_a_classroom_to_another_teacher(self):
        self.assertEqual(self.move(self.admin, self.class_a, self.teacher_b).status_code, 200)
        self.class_a.refresh_from_db()
        self.assertEqual(self.class_a.teacher_id, self.teacher_b.id)
        # the new teacher sees it (and its students); the old one no longer does
        ids = {c['id'] for c in self.client_for(self.teacher_b.user).get('/api/app-data').json()['classrooms']}
        self.assertIn(f'c-{self.class_a.id}', ids)
        ids = {c['id'] for c in self.client_for(self.teacher_a.user).get('/api/app-data').json()['classrooms']}
        self.assertNotIn(f'c-{self.class_a.id}', ids)
        self.assertEqual(self.class_a.students.count(), 2)

    def test_manager_moves_a_classroom_within_their_branch(self):
        self.assertEqual(self.move(self.bk.user, self.class_a, self.teacher_c).status_code, 200)
        self.class_a.refresh_from_db()
        self.assertEqual(self.class_a.teacher_id, self.teacher_c.id)

    def test_manager_cannot_hand_a_classroom_to_a_teacher_outside_their_branch(self):
        self.assertEqual(self.move(self.bk.user, self.class_a, self.teacher_b).status_code, 404)
        self.class_a.refresh_from_db()
        self.assertEqual(self.class_a.teacher_id, self.teacher_a.id)

    def test_teacher_cannot_reassign_a_classroom(self):
        self.assertEqual(self.move(self.teacher_a.user, self.class_a, self.teacher_b).status_code, 403)
        self.class_a.refresh_from_db()
        self.assertEqual(self.class_a.teacher_id, self.teacher_a.id)

    def test_unknown_teacher_is_rejected(self):
        res = self.put(self.client_for(self.admin), f'/api/classrooms/c-{self.class_a.id}', {'teacherId': 't-99999'})
        self.assertEqual(res.status_code, 404)


class AttendanceNoteTests(ApiTestCase):
    """Teachers write a note per student and session; it must survive routine re-marking."""

    DAY = '2026-10-01'

    def mark(self, client, student=None, **kw):
        payload = {'classroomId': f'c-{self.class_a.id}', 'studentId': f's-{(student or self.s1).id}',
                   'date': self.DAY, 'status': 'present'}
        payload.update(kw)
        return self.post(client, '/api/attendance', payload)

    def note_of(self, student=None):
        return Attendance.objects.get(student=student or self.s1, date=self.DAY).note

    def test_a_note_can_be_saved_for_a_present_student_too(self):
        client = self.client_for(self.teacher_a.user)
        self.mark(client, note='Great participation today')
        self.assertEqual(self.note_of(), 'Great participation today')
        self.assertEqual(Attendance.objects.get().status, 'present')

    def test_changing_status_without_sending_a_note_keeps_the_note(self):
        client = self.client_for(self.teacher_a.user)
        self.mark(client, status='absent', note='Doctor appointment')
        self.mark(client, status='excused')  # note not sent
        self.assertEqual(self.note_of(), 'Doctor appointment')
        self.assertEqual(Attendance.objects.get().status, 'excused')

    def test_an_empty_note_clears_it(self):
        client = self.client_for(self.teacher_a.user)
        self.mark(client, note='Late bus')
        self.mark(client, note='')
        self.assertEqual(self.note_of(), '')

    def test_mark_all_present_does_not_erase_notes(self):
        client = self.client_for(self.teacher_a.user)
        self.mark(client, student=self.s1, status='absent', note='Sick')
        self.mark(client, student=self.s2, status='present', note='Needs help with fractions')
        res = self.post(client, '/api/attendance/bulk', {
            'classroomId': f'c-{self.class_a.id}', 'date': self.DAY, 'status': 'present',
            'studentIds': [f's-{self.s1.id}', f's-{self.s2.id}']})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.note_of(self.s1), 'Sick')
        self.assertEqual(self.note_of(self.s2), 'Needs help with fractions')
        self.assertEqual(Attendance.objects.get(student=self.s1, date=self.DAY).status, 'present')

    def test_bulk_records_can_set_notes(self):
        client = self.client_for(self.teacher_a.user)
        self.post(client, '/api/attendance/bulk', {
            'classroomId': f'c-{self.class_a.id}', 'date': self.DAY,
            'records': [{'studentId': f's-{self.s1.id}', 'status': 'absent', 'note': 'Travelling'}]})
        self.assertEqual(self.note_of(), 'Travelling')

    def test_notes_are_limited_in_length(self):
        res = self.mark(self.client_for(self.teacher_a.user), note='x' * 501)
        self.assertEqual(res.status_code, 400)

    def test_notes_appear_in_the_data_of_teacher_manager_and_admin(self):
        self.mark(self.client_for(self.teacher_a.user), note='Ask about homework')
        for user in (self.teacher_a.user, self.admin):
            records = self.client_for(user).get('/api/app-data').json()['attendance']
            self.assertEqual([r['note'] for r in records], ['Ask about homework'])

    def test_a_student_cannot_write_notes(self):
        res = self.mark(self.client_for(self.s1.user), note='I was here')
        self.assertEqual(res.status_code, 403)


class StudentRankPrivacyTests(ApiTestCase):
    def test_students_are_never_told_how_many_students_there_are(self):
        data = self.client_for(self.s1.user).get('/api/app-data').json()
        self.assertEqual(set(data['rank']), {'branch', 'local', 'global'})
        raw = self.client_for(self.s1.user).get('/api/app-data').content.decode()
        self.assertNotIn('Total', json.dumps(data['rank']))
        self.assertNotIn('"localTotal"', raw)
        self.assertNotIn('"globalTotal"', raw)


class TeacherRemovalSafetyTests(ApiTestCase):
    """Removing a teacher must remove ONLY the teacher: classrooms, notes, students,
    homework and chat stay. (A classroom may exist without a teacher until one is assigned.)"""

    DAY = '2026-10-01'

    def setUp(self):
        super().setUp()
        self.class_a.shared_with.add(self.teacher_b)  # Tom also has access to Tara's class
        self.note = Attendance.objects.create(
            classroom=self.class_a, student=self.s1, date=self.DAY, status='absent',
            note='Doctor appointment', marked_by='Tara A',
        )
        Attendance.objects.create(classroom=self.class_a, student=self.s2, date=self.DAY, status='present',
                                  note='Great participation', marked_by='Tara A')
        # content created through the API, the way the app does it
        teacher_client = self.client_for(self.teacher_a.user)
        cid = f'c-{self.class_a.id}'
        self.post(teacher_client, '/api/homework', {'classroomId': cid, 'title': 'Chapter 3 exercises'})
        self.post(teacher_client, '/api/messages', {'classroomId': cid, 'text': 'Remember the quiz on Monday'})
        self.post(self.client_for(self.s1.user), '/api/messages', {'classroomId': cid, 'text': 'Thanks!'})
        self.teacher_user_id = self.teacher_a.user_id

    def remove_teacher(self, by=None, teacher=None):
        teacher = teacher or self.teacher_a
        return (by or self.client_for(self.admin)).delete(f'/api/teachers/t-{teacher.id}')

    def app_data(self, user):
        res = self.client_for(user).get('/api/app-data')
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    # -- the main guarantee -----------------------------------------------------------------
    def test_removing_a_teacher_removes_only_the_teacher(self):
        before = {
            'students': Student.objects.count(), 'attendance': Attendance.objects.count(),
            'homework': Homework.objects.count(), 'messages': ChatMessage.objects.count(),
            'classrooms': Classroom.objects.count(),
        }
        res = self.remove_teacher()
        self.assertEqual(res.status_code, 200, res.content)

        # the teacher is gone ...
        self.assertFalse(Teacher.objects.filter(id=self.teacher_a.id).exists())
        self.assertFalse(User.objects.filter(id=self.teacher_user_id).exists())
        # ... and nothing else is
        self.assertEqual(Classroom.objects.count(), before['classrooms'])
        self.assertEqual(Student.objects.count(), before['students'])
        self.assertEqual(Attendance.objects.count(), before['attendance'])
        self.assertEqual(Homework.objects.count(), before['homework'])
        self.assertEqual(ChatMessage.objects.count(), before['messages'])

        self.class_a.refresh_from_db()
        self.assertIsNone(self.class_a.teacher_id)
        self.assertEqual(self.class_a.students.count(), 2)
        self.assertEqual(Attendance.objects.get(id=self.note.id).note, 'Doctor appointment')
        # other classes and teachers are untouched
        self.class_b.refresh_from_db()
        self.assertEqual(self.class_b.teacher_id, self.teacher_b.id)
        # the deleted teacher's own access rows are gone; Tom's access to the class stays
        self.assertEqual(list(self.class_a.shared_with.all()), [self.teacher_b])

    def test_direct_deletion_of_the_user_is_safe_too(self):
        """Not only through the API: Django admin, shell or any future code path."""
        self.teacher_a.user.delete()
        self.assertTrue(Classroom.objects.filter(id=self.class_a.id).exists())
        self.assertEqual(Attendance.objects.filter(classroom=self.class_a).count(), 2)
        self.assertEqual(Homework.objects.count(), 1)
        self.assertEqual(ChatMessage.objects.count(), 2)

    def test_a_branch_manager_removing_a_teacher_keeps_everything_as_well(self):
        self.class_a.branch = 'Bordj Kiffan'
        self.class_a.save()
        manager = Manager.objects.create(user=make_user('bk@t.com', 'Bea', 'Kiffan'), branch='Bordj Kiffan')
        res = self.remove_teacher(by=self.client_for(manager.user))
        self.assertEqual(res.status_code, 200, res.content)
        data = self.app_data(manager.user)
        self.assertEqual([c['name'] for c in data['classrooms']], ['Class A'])
        self.assertEqual(len(data['students']), 2)
        self.assertEqual(len(data['attendance']), 2)

    # -- what people see afterwards ---------------------------------------------------------
    def test_the_work_of_a_removed_teacher_keeps_their_name(self):
        self.remove_teacher()
        data = self.app_data(self.admin)
        cls = next(c for c in data['classrooms'] if c['id'] == f'c-{self.class_a.id}')
        self.assertIsNone(cls['teacherId'])
        self.assertIsNone(cls['teacher'])
        self.assertEqual([h['teacherName'] for h in data['homeworks']], ['Tara A'])
        by_text = {m['text']: m for m in data['messages']}
        self.assertEqual(by_text['Remember the quiz on Monday']['senderName'], 'Tara A')
        self.assertEqual(by_text['Remember the quiz on Monday']['senderRole'], 'teacher')
        self.assertEqual(by_text['Thanks!']['senderName'], 'Sam User')
        self.assertEqual(sorted(a['markedBy'] for a in data['attendance']), ['Tara A', 'Tara A'])

    def test_rows_made_without_a_name_snapshot_get_a_generic_name(self):
        legacy_hw = Homework.objects.create(classroom=self.class_a, created_by=self.teacher_a, title='Old homework')
        Homework.objects.filter(id=legacy_hw.id).update(created_by_name='')
        legacy_msg = ChatMessage.objects.create(classroom=self.class_a, sender=self.teacher_a.user, body='Old message')
        ChatMessage.objects.filter(id=legacy_msg.id).update(sender_name='', sender_role='')
        self.remove_teacher()
        data = self.app_data(self.admin)
        self.assertIn('Former teacher', [h['teacherName'] for h in data['homeworks']])
        old = next(m for m in data['messages'] if m['text'] == 'Old message')
        self.assertEqual((old['senderName'], old['senderRole']), ('Former member', 'teacher'))

    def test_every_role_can_still_load_the_app_when_a_classroom_has_no_teacher(self):
        self.remove_teacher()
        for user in (self.admin, self.teacher_b.user, self.s1.user, self.s3.user):
            self.app_data(user)  # no crash
        for user in (self.admin, self.teacher_b.user, self.s1.user):
            res = self.client_for(user).get(f'/api/messages?classroomId=c-{self.class_a.id}')
            self.assertEqual(res.status_code, 200, res.content)
        mine = self.app_data(self.s1.user)['classrooms']
        self.assertEqual([c['name'] for c in mine], ['Class A'])
        self.assertIsNone(mine[0]['teacherId'])

    def test_an_unowned_classroom_is_not_shown_to_teachers_without_access(self):
        teacher_c = Teacher.objects.create(user=make_user('tc@t.com', 'Tina', 'C'))
        self.remove_teacher()
        self.assertEqual(self.app_data(teacher_c.user)['classrooms'], [])
        res = self.client_for(teacher_c.user).get(f'/api/messages?classroomId=c-{self.class_a.id}')
        self.assertEqual(res.status_code, 404)

    # -- carrying on without a teacher ------------------------------------------------------
    def test_the_admin_can_assign_a_new_teacher_to_the_classroom(self):
        self.remove_teacher()
        res = self.put(self.client_for(self.admin), f'/api/classrooms/c-{self.class_a.id}',
                       {'teacherId': f't-{self.teacher_b.id}'})
        self.assertEqual(res.status_code, 200, res.content)
        self.class_a.refresh_from_db()
        self.assertEqual(self.class_a.teacher_id, self.teacher_b.id)
        self.assertEqual(Attendance.objects.filter(classroom=self.class_a).count(), 2)  # history came along

    def test_a_shared_teacher_cannot_delete_or_edit_an_unowned_classroom(self):
        self.remove_teacher()
        client = self.client_for(self.teacher_b.user)  # still has shared access, but is not the owner
        self.assertEqual(client.delete(f'/api/classrooms/c-{self.class_a.id}').status_code, 403)
        self.assertEqual(self.put(client, f'/api/classrooms/c-{self.class_a.id}', {'name': 'Hijack'}).status_code, 403)
        self.assertTrue(Classroom.objects.filter(id=self.class_a.id, name='Class A').exists())

    def test_attendance_and_homework_still_work_in_an_unowned_classroom(self):
        self.remove_teacher()
        admin = self.client_for(self.admin)
        res = self.post(admin, '/api/attendance', {'classroomId': f'c-{self.class_a.id}', 'studentId': f's-{self.s1.id}',
                                                   'date': '2026-10-02', 'status': 'present', 'note': 'Back at school'})
        self.assertEqual(res.status_code, 200, res.content)
        res = self.post(admin, '/api/homework', {'classroomId': f'c-{self.class_a.id}', 'title': 'Revision sheet'})
        self.assertEqual(res.status_code, 200, res.content)
        data = self.app_data(self.admin)
        self.assertIn('Revision sheet', [h['title'] for h in data['homeworks']])

    # -- the other deletions behave as before -----------------------------------------------
    def test_removing_a_student_removes_that_student_and_their_own_records_only(self):
        res = self.client_for(self.admin).delete(f'/api/students/s-{self.s1.id}')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertFalse(Student.objects.filter(id=self.s1.id).exists())
        self.assertFalse(Attendance.objects.filter(student_id=self.s1.id).exists())
        self.assertEqual(ChatMessage.objects.filter(body='Thanks!').count(), 0)  # the student's own chat message
        # the class, the other student, the teacher and the teacher's work are untouched
        self.assertTrue(Classroom.objects.filter(id=self.class_a.id, teacher=self.teacher_a).exists())
        self.assertTrue(Student.objects.filter(id=self.s2.id).exists())
        self.assertEqual(Attendance.objects.filter(student=self.s2).count(), 1)
        self.assertEqual(Homework.objects.count(), 1)
        self.assertEqual(ChatMessage.objects.filter(body='Remember the quiz on Monday').count(), 1)

    def test_deleting_a_classroom_is_a_deliberate_action_that_removes_its_content(self):
        res = self.client_for(self.teacher_a.user).delete(f'/api/classrooms/c-{self.class_a.id}')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertFalse(Classroom.objects.filter(id=self.class_a.id).exists())
        self.assertEqual(Attendance.objects.count(), 0)
        self.assertEqual(Student.objects.count(), 3)  # students are never deleted with a class
        self.assertTrue(Teacher.objects.filter(id=self.teacher_a.id).exists())


class PhysicalCoinTests(ApiTestCase):
    """Coins handed over in real life are tracked apart from the virtual coins used in the store."""

    def setUp(self):
        super().setUp()
        self.s1.points = Decimal('25')  # 25 points = 2 coins earned
        self.s1.coins = 5               # virtual balance (not the same number on purpose)
        self.s1.save()

    def hand_over(self, user, student=None):
        return self.post(self.client_for(user), f'/api/students/s-{(student or self.s1).id}/coins/handover', {})

    def undo(self, user, student=None):
        return self.post(self.client_for(user), f'/api/students/s-{(student or self.s1).id}/coins/handover/undo', {})

    def student_row(self, viewer, student=None):
        data = self.client_for(viewer).get('/api/app-data').json()
        return next(s for s in data['students'] if s['id'] == f's-{(student or self.s1).id}')

    def test_shows_how_many_coins_are_still_to_hand_over(self):
        row = self.student_row(self.teacher_a.user)
        self.assertEqual((row['coinsGiven'], row['coinsToGive'], row['coins']), (0, 2, 5))

    def test_handing_over_marks_the_coins_as_given_and_never_changes_the_virtual_coins(self):
        res = self.hand_over(self.teacher_a.user)
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertEqual((body['handedOver'], body['coinsGiven'], body['coinsToGive']), (2, 2, 0))
        self.s1.refresh_from_db()
        self.assertEqual(self.s1.coins, 5)          # virtual coins untouched
        self.assertEqual(self.s1.points, Decimal('25'))
        row = self.student_row(self.teacher_a.user)
        self.assertEqual((row['coinsGiven'], row['coinsToGive'], row['coins']), (2, 0, 5))

    def test_nothing_to_hand_over_is_refused(self):
        self.hand_over(self.teacher_a.user)
        res = self.hand_over(self.teacher_a.user)
        self.assertEqual(res.status_code, 400)
        self.assertEqual(CoinHandover.objects.count(), 1)

    def test_new_points_create_new_coins_to_hand_over(self):
        self.hand_over(self.teacher_a.user)
        self.post(self.client_for(self.teacher_a.user), f'/api/students/s-{self.s1.id}/points/add', {'amount': 16})  # 41 pts = 4 coins
        row = self.student_row(self.teacher_a.user)
        self.assertEqual((row['coinsGiven'], row['coinsToGive']), (2, 2))
        res = self.hand_over(self.teacher_a.user)
        self.assertEqual(res.json()['handedOver'], 2)
        self.assertEqual(self.student_row(self.teacher_a.user)['coinsGiven'], 4)

    def test_to_give_never_goes_negative_when_points_are_taken_away(self):
        self.hand_over(self.teacher_a.user)  # 2 given
        self.post(self.client_for(self.teacher_a.user), f'/api/students/s-{self.s1.id}/points/subtract', {'amount': 20})  # 5 pts
        row = self.student_row(self.teacher_a.user)
        self.assertEqual((row['coinsGiven'], row['coinsToGive']), (2, 0))

    def test_undo_takes_back_only_the_last_hand_over(self):
        self.hand_over(self.teacher_a.user)  # 2
        self.post(self.client_for(self.teacher_a.user), f'/api/students/s-{self.s1.id}/points/add', {'amount': 10})  # 35 pts = 3 coins
        self.hand_over(self.teacher_a.user)  # +1
        res = self.undo(self.teacher_a.user)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual((res.json()['undone'], res.json()['coinsGiven'], res.json()['coinsToGive']), (1, 2, 1))
        self.s1.refresh_from_db()
        self.assertEqual(self.s1.coins, 5 + 1)  # +1 virtual coin earned from the added points; undo did not change it

    def test_undo_with_nothing_to_undo_is_refused(self):
        self.assertEqual(self.undo(self.teacher_a.user).status_code, 400)

    def test_the_hand_over_is_recorded_with_who_did_it(self):
        self.hand_over(self.teacher_a.user)
        record = CoinHandover.objects.get()
        self.assertEqual((record.student_id, record.coins, record.given_by_name), (self.s1.id, 2, 'Tara A'))

    def test_the_last_hand_over_shows_when_and_by_whom_so_a_teacher_can_check_a_claim(self):
        row = self.student_row(self.teacher_a.user)
        self.assertEqual((row['lastHandover'], row['lastHandoverAt'], row['lastHandoverBy']), (0, None, ''))
        self.hand_over(self.teacher_a.user)
        row = self.student_row(self.admin)
        self.assertEqual((row['lastHandover'], row['lastHandoverBy']), (2, 'Tara A'))
        self.assertRegex(row['lastHandoverAt'], r'^\d{4}-\d{2}-\d{2}T')
        self.undo(self.teacher_a.user)
        row = self.student_row(self.admin)
        self.assertEqual((row['lastHandover'], row['lastHandoverAt'], row['lastHandoverBy']), (0, None, ''))

    def test_admin_and_branch_manager_can_hand_over_but_only_in_their_scope(self):
        self.class_a.branch = 'Bordj Kiffan'
        self.class_a.save()
        bk = Manager.objects.create(user=make_user('bk@t.com', 'Bea', 'Kiffan'), branch='Bordj Kiffan')
        other = Manager.objects.create(user=make_user('or@t.com', 'Omar', 'Oran'), branch='Oran')
        self.assertEqual(self.hand_over(other.user).status_code, 404)
        self.assertEqual(self.hand_over(bk.user).status_code, 200)
        self.assertEqual(self.undo(self.admin).status_code, 200)

    def test_a_teacher_cannot_touch_students_of_other_classes_and_students_cannot_at_all(self):
        self.s3.points = Decimal('50')
        self.s3.save()
        self.assertEqual(self.hand_over(self.teacher_a.user, self.s3).status_code, 404)
        self.assertEqual(self.hand_over(self.s1.user).status_code, 403)
        self.assertEqual(self.undo(self.s1.user).status_code, 403)
        self.assertEqual(CoinHandover.objects.count(), 0)

    def test_a_student_sees_their_own_physical_coins(self):
        self.hand_over(self.teacher_a.user)
        row = self.student_row(self.s1.user)
        self.assertEqual((row['coinsGiven'], row['coinsToGive']), (2, 0))

    def test_hand_overs_go_away_with_the_student_only(self):
        self.hand_over(self.teacher_a.user)
        self.client_for(self.admin).delete(f'/api/students/s-{self.s1.id}')
        self.assertEqual(CoinHandover.objects.count(), 0)
        self.assertTrue(Student.objects.filter(id=self.s2.id).exists())
