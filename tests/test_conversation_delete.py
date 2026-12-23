"""Offline tests for conversation soft deletion and the audit-only read path."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from backend.core.api.v1.conversation import delete_conversation, router
from backend.core.modules.conversation import service
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import _SESSION_STACK


class ConversationDeleteTest(unittest.TestCase):
    def setUp(self):
        self.db = MagicMock()
        token = _SESSION_STACK.set((self.db,))
        self.addCleanup(_SESSION_STACK.reset, token)
        self.record = self.enterContext(patch.object(service, 'record'))
        self.svc = service.ConversationService()
        self.user = SimpleNamespace(user_id=7)
        self.row = SimpleNamespace(session_id=12, user_id=7, state_revision=3, created_at=None, last_active_at=None,
                                   dynamic_state_json={'title': 'history'})
        self.db.execute.return_value.one_or_none.return_value = self.row
        self.db.execute.return_value.scalar_one_or_none.return_value = None

    def test_delete_owner_preserves_state_messages_and_audits_once(self):
        self.assertTrue(any(r.path == '/conversations/{conversation_id}' and 'DELETE' in r.methods
                            for r in router.routes))
        self.assertTrue(delete_conversation('abc', self.user)['data']['deleted'])
        lock, active, update = self.db.execute.call_args_list
        self.assertIn('FOR UPDATE', str(lock.args[0]))
        self.assertIn('user_id = :uid', str(lock.args[0]))
        self.assertEqual(lock.args[1], {'pid': 'abc', 'uid': 7})
        self.assertIn('agent_run', str(active.args[0]))
        self.assertIn('state_revision + 1', str(update.args[0]))
        state = json.loads(update.args[1]['state'])
        self.assertEqual(state['title'], 'history')
        self.assertTrue(state['deleted_at'])
        self.row.dynamic_state_json = state
        self.svc.delete_conversation('abc', 7)
        self.record.assert_called_once()
        self.assertEqual(self.record.call_args.kwargs['object_id'], 'abc')
        self.assertEqual(self.record.call_args.kwargs['event_code'], 'conversation_deleted')

    def test_missing_or_other_owner(self):
        self.db.execute.return_value.one_or_none.return_value = None
        with self.assertRaises(ApiError) as error:
            self.svc.delete_conversation('abc', 8)
        self.assertEqual(error.exception.status_code, 404)
        self.assertEqual(self.db.execute.call_count, 1)
        self.record.assert_not_called()

    def test_running_conflict(self):
        self.db.execute.return_value.scalar_one_or_none.return_value = 1
        with self.assertRaises(ApiError) as error:
            self.svc.delete_conversation('abc', 7)
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(self.db.execute.call_count, 2)
        self.record.assert_not_called()

    def test_visibility_filter_and_audit(self):
        self.svc.list_conversations(7, 1, 30)
        for call in self.db.execute.call_args_list:
            self.assertIn("->>'deleted_at' IS NULL", str(call.args[0]))
        self.svc.get_conversation('abc', 7)
        self.assertIn("->>'deleted_at' IS NULL", str(self.db.execute.call_args.args[0]))
        self.row.dynamic_state_json['deleted_at'] = '2026-12-23'
        with self.assertRaises(ApiError):
            self.svc.effective_policy('abc', 7)
        with self.assertRaises(ApiError):
            self.svc.update_policy_overrides('abc', 7, {}, expected_revision=3)
        self.assertEqual(self.svc.effective_policy('abc', audit=True)['conversation_id'], 'abc')
        with patch.object(service.AuthorizationService, 'resolve_permissions', return_value={'perm_version': 1}):
            self.db.execute.return_value.all.return_value = [SimpleNamespace(
                public_id='msg', role='user', content='kept', created_at=None)]
            self.assertEqual(self.svc.list_messages('abc', audit=True)[0]['content'], 'kept')
            self.assertNotIn('deleted_at', str(self.db.execute.call_args_list[-2].args[0]))
