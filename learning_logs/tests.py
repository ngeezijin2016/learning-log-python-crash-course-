from unittest.mock import patch

from django.test import TestCase

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.urls import reverse

from .models import Entry, SiteBanner, Topic


class TopicOwnershipTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.owner = user_model.objects.create_user(
            username='topic-owner', password='test-password'
        )
        self.other_user = user_model.objects.create_user(
            username='other-user', password='test-password'
        )
        self.topic = Topic.objects.create(text='Private topic', owner=self.owner)
        self.entry = Entry.objects.create(topic=self.topic, text='Private entry')

    def test_settings_requires_authentication(self):
        response = self.client.get(reverse('learning_logs:settings'))

        self.assertRedirects(
            response,
            f"{reverse('accounts:login')}?next={reverse('learning_logs:settings')}",
        )

    def test_other_user_cannot_view_topic(self):
        self.client.force_login(self.other_user)

        response = self.client.get(
            reverse('learning_logs:topic', args=[self.topic.id])
        )

        self.assertEqual(response.status_code, 404)

    def test_other_user_cannot_delete_topic(self):
        self.client.force_login(self.other_user)

        response = self.client.post(f'/delete_topic_ajax/{self.topic.id}/')

        self.assertEqual(response.status_code, 404)
        self.assertTrue(Topic.objects.filter(pk=self.topic.id).exists())

    def test_other_user_cannot_delete_entry(self):
        self.client.force_login(self.other_user)

        response = self.client.post(f'/delete_entry_ajax/{self.entry.id}/')

        self.assertEqual(response.status_code, 404)
        self.assertTrue(Entry.objects.filter(pk=self.entry.id).exists())


class DashboardViewTests(TestCase):
    def test_dashboard_renders_for_authenticated_user(self):
        user_model = get_user_model()
        user = user_model.objects.create_user(
            username='dashboard-user', password='test-password'
        )
        self.client.force_login(user)

        response = self.client.get(reverse('learning_logs:dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Learning Log Dashboard')


class AdminPortalAccessTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(
            username='regular-user', password='test-password'
        )
        self.staff = user_model.objects.create_user(
            username='staff-user', password='test-password', is_staff=True
        )
        cache.clear()

    def test_admin_portal_requires_authenticated_staff(self):
        portal_url = reverse('learning_logs:admin_portal')

        self.assertEqual(self.client.get(portal_url).status_code, 302)

        self.client.force_login(self.user)
        self.assertEqual(self.client.get(portal_url).status_code, 302)

        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(portal_url).status_code, 200)

    def test_lock_portal_revokes_unlock_before_banner_action(self):
        self.client.force_login(self.staff)
        session = self.client.session
        session['admin_portal_unlocked_user_id'] = self.staff.pk
        session.save()
        banner = SiteBanner.objects.create(message='Notice', is_active=False)

        self.client.post(
            reverse('learning_logs:admin_portal'),
            {'action': 'lock_portal'},
        )
        response = self.client.post(reverse('learning_logs:toggle_banner'))

        self.assertEqual(response.status_code, 302)
        banner.refresh_from_db()
        self.assertFalse(banner.is_active)

    def test_failed_unlock_attempts_are_throttled_per_staff_user(self):
        self.client.force_login(self.staff)
        portal_url = reverse('learning_logs:admin_portal')

        with patch('learning_logs.views.verify_passcode', return_value=False) as check:
            for _ in range(5):
                self.client.post(
                    portal_url,
                    {'action': 'unlock_portal', 'password': 'wrong'},
                )
            self.client.post(
                portal_url,
                {'action': 'unlock_portal', 'password': 'wrong'},
            )

        self.assertEqual(check.call_count, 5)
        self.assertEqual(cache.get(f'admin_fail:{self.staff.pk}'), 5)

    def test_non_staff_cannot_toggle_banner_with_old_unlock_flag(self):
        self.client.force_login(self.user)
        session = self.client.session
        session['admin_portal_unlocked_user_id'] = self.user.pk
        session.save()
        banner = SiteBanner.objects.create(message='Notice', is_active=False)

        response = self.client.post(reverse('learning_logs:toggle_banner'))

        self.assertEqual(response.status_code, 302)
        banner.refresh_from_db()
        self.assertFalse(banner.is_active)
