from django.db import models
from django.contrib.auth.models import User


def person_name(user):
    """The name shown for a person (same rule as the API's display_name)."""
    return f'{user.first_name} {user.last_name}'.strip() or user.username


def person_role(user):
    """admin / manager / teacher / student, as the app understands them."""
    if user.is_superuser:
        return 'admin'
    if Manager.objects.filter(user=user).exists():
        return 'manager'
    return 'teacher' if Teacher.objects.filter(user=user).exists() else 'student'


class Student(models.Model):
    user     = models.OneToOneField(User, on_delete=models.CASCADE)
    points   = models.DecimalField(max_digits=8, decimal_places=1, default=0)
    coins    = models.IntegerField(default=0)
    age      = models.IntegerField(default=0)  
    division = models.CharField(max_length=50, default="Class A")

    def __str__(self):
        return self.user.username


class Teacher(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)

    def __str__(self):
        return self.user.username


class Manager(models.Model):
    """A branch manager: sits between the admin and the teachers and only ever
    sees the classes, students and teachers of their own branch."""
    user   = models.OneToOneField(User, on_delete=models.CASCADE)
    branch = models.CharField(max_length=20)  # one of the BRANCHES in core/api.py

    def __str__(self):
        return f"{self.user.username} ({self.branch})"


class Classroom(models.Model):
    name        = models.CharField(max_length=100)
    branch      = models.CharField(max_length=20, blank=True, default='')  # Bordj Kiffan, Rouissou, Oran, Online
    specialty   = models.CharField(max_length=50, blank=True, default='')  # SO 1-3, Make 1-3, Common, Business
    session_time = models.CharField(max_length=50, blank=True, default='') # e.g. "2" or "2 hours"
    # Removing a teacher must never remove their classrooms (nor the students, notes, homework and chat
    # inside them): the classroom just has no teacher until the administration assigns a new one.
    teacher     = models.ForeignKey(Teacher, on_delete=models.SET_NULL, null=True, blank=True)
    shared_with = models.ManyToManyField(
        Teacher,
        blank=True,
        related_name='shared_classrooms',
    )
    students    = models.ManyToManyField(Student)

    def __str__(self):
        return self.name


class Homework(models.Model):
    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name='homeworks',
    )
    # Homework outlives the teacher who posted it; the name is kept so "posted by" still reads well.
    created_by = models.ForeignKey(Teacher, on_delete=models.SET_NULL, null=True, blank=True)
    created_by_name = models.CharField(max_length=150, blank=True, default='')
    title = models.CharField(max_length=160)
    description = models.TextField(blank=True)
    due_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if self.created_by_id and not self.created_by_name:
            self.created_by_name = person_name(self.created_by.user)[:150]
        super().save(*args, **kwargs)

    def __str__(self):
        return self.title


class ChatMessage(models.Model):
    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name='messages',
    )
    # Messages outlive their sender (e.g. a removed teacher): the class chat keeps its history.
    # The sender's name and role are saved with the message so it still shows who wrote it.
    sender = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    sender_name = models.CharField(max_length=150, blank=True, default='')
    sender_role = models.CharField(max_length=10, blank=True, default='')
    body = models.TextField(max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']

    def save(self, *args, **kwargs):
        if self.sender_id and not (self.sender_name and self.sender_role):
            self.sender_name = self.sender_name or person_name(self.sender)[:150]
            self.sender_role = self.sender_role or person_role(self.sender)
        super().save(*args, **kwargs)


class Attendance(models.Model):
    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name='attendances',
    )
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name='attendances',
    )
    date = models.DateField()
    status = models.CharField(max_length=20, default='present')  # present, absent, late, excused
    note = models.TextField(blank=True, default='')
    marked_by = models.CharField(max_length=150, blank=True, default='')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-date', 'id']
        unique_together = ('classroom', 'student', 'date')


class Product(models.Model):
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True, default='')
    price_coins = models.IntegerField(default=1)
    stock = models.IntegerField(default=0)
    category = models.CharField(max_length=100, default='General')
    image_url = models.TextField(blank=True, default='')
    icon = models.CharField(max_length=50, blank=True, default='Gift')
    is_available = models.BooleanField(default=True)
    # Each branch runs its own shop. '' = sold in every branch (shared reward, managed by the admin).
    branch = models.CharField(max_length=20, blank=True, default='', db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'core_product'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.name} ({self.price_coins} coins)"


class StoreOrder(models.Model):
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='store_orders')
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True, related_name='orders')
    product_name = models.CharField(max_length=200)
    cost_coins = models.IntegerField()
    status = models.CharField(max_length=30, default='pending')  # pending, approved, rejected, completed
    notes = models.TextField(blank=True, default='')
    rejection_reason = models.TextField(blank=True, default='')
    refunded = models.BooleanField(default=False)
    # The branch whose manager hands the reward over (and whose QR scanner accepts the voucher).
    branch = models.CharField(max_length=20, blank=True, default='', db_index=True)
    # Random, unguessable code shown as a QR voucher once the request is approved.
    voucher_code = models.CharField(max_length=64, unique=True, null=True, blank=True)
    redeemed_at = models.DateTimeField(null=True, blank=True)
    redeemed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='redeemed_orders')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'core_store_order'
        ordering = ['-created_at']

    def __str__(self):
        return f"Order #{self.id}: {self.product_name} by {self.student.user.username} ({self.status})"



class ProductImage(models.Model):
    """Reward images are kept in the database so they survive redeploys
    (the web server's disk is wiped on every deploy on Render's free plan)."""
    name = models.CharField(max_length=80, unique=True)  # random file name, e.g. 3f2a....png
    content_type = models.CharField(max_length=50)
    data = models.BinaryField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'core_product_image'


class CoinHandover(models.Model):
    """Coins physically handed to a student (the real tokens), recorded by a teacher / manager / admin.

    This is separate from Student.coins, the virtual balance used in the store: handing coins over
    never changes the virtual balance.  Coins still to hand over = coins earned from points
    (points // 10) minus everything handed over so far.
    """
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='coin_handovers')
    coins = models.PositiveIntegerField()
    given_by_name = models.CharField(max_length=150, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']

    def __str__(self):
        return f'{self.coins} coins -> {self.student_id}'
