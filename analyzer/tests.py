import io
import json
from unittest.mock import patch

import groq
import httpx

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils.html import escape

from .helpers import extract_cv_summary, extract_jd_summary, parse_json_response
from .models import GapAnalysis
from .ratelimit import client_ip
from .scoring import compute_match_score


SAMPLE_ANALYSES = [
    {
        'name': 'balanced_junior_data_analyst',
        'job_title': 'Junior Data Analyst',
        'cv_text': (
            'Alex Morgan\n'
            'Profile: Early-career analyst with 1.5 years '
            'of reporting experience.\n'
            'Skills: SQL, Excel, Tableau, basic Python, '
            'A/B testing, stakeholder communication.\n'
            'Experience: Built weekly dashboards, analyzed '
            'A/B tests, and presented findings.'
        ),
        'jd_text': (
            'Junior Data Analyst role. Requirements: 1+ year analytics, '
            'strong SQL/Excel, BI tools, stakeholder communication, '
            'A/B testing, plus Python and dbt/BigQuery '
            'as nice-to-have.'
        ),
        # SQL, Excel, A/B testing, communication: 4 strong required (12 of 12);
        # Python partial preferred (0.5 of 1); dbt preferred gap (0 of 1).
        # 12.5 / 14 = 89.
        'matches': [
            {'skill': 'SQL', 'importance': 'required', 'confidence': 'strong'},
            {'skill': 'Excel', 'importance': 'required', 'confidence': 'strong'},
            {'skill': 'A/B testing', 'importance': 'required', 'confidence': 'strong'},
            {'skill': 'Stakeholder communication', 'importance': 'required', 'confidence': 'strong'},
            {'skill': 'Python', 'importance': 'preferred', 'confidence': 'partial'},
        ],
        'gaps': [{'skill': 'dbt', 'importance': 'preferred', 'severity': 'minor'}],
        'expected_score': 89,
    },
    {
        'name': 'high_match_bi_analyst',
        'job_title': 'BI Analyst',
        'cv_text': (
            'Priya Shah\n'
            'Summary: BI Analyst with 3 years in SaaS reporting.\n'
            'Skills: advanced SQL, Power BI, Tableau, Python, '
            'dbt fundamentals.\n'
            'Experience: built recurring KPI dashboards and '
            'partnered with RevOps/Product.'
        ),
        'jd_text': (
            'BI Analyst for SaaS. Must have 2+ years analytics, '
            'strong SQL, Power BI or Tableau, KPI dashboards, '
            'and cross-functional communication. Preferred: Python, '
            'dbt, and subscription metrics.'
        ),
        # 4 strong required (12 of 12); Python strong preferred (1 of 1);
        # dbt partial preferred (0.5 of 1); subscription metrics gap (0 of 1).
        # 13.5 / 15 = 90.
        'matches': [
            {'skill': 'SQL', 'importance': 'required', 'confidence': 'strong'},
            {'skill': 'Power BI', 'importance': 'required', 'confidence': 'strong'},
            {'skill': 'KPI dashboards', 'importance': 'required', 'confidence': 'strong'},
            {'skill': 'Cross-functional communication', 'importance': 'required', 'confidence': 'strong'},
            {'skill': 'Python', 'importance': 'preferred', 'confidence': 'strong'},
            {'skill': 'dbt', 'importance': 'preferred', 'confidence': 'partial'},
        ],
        'gaps': [{'skill': 'Subscription metrics', 'importance': 'preferred', 'severity': 'minor'}],
        'expected_score': 90,
    },
    {
        'name': 'low_match_ml_engineer',
        'job_title': 'Machine Learning Engineer',
        'cv_text': (
            'Jordan Lee\n'
            'Profile: Customer support specialist transitioning into tech.\n'
            'Skills: Zendesk, customer communication, basic Excel.\n'
            'Experience: support tickets, help-center documentation, '
            'spreadsheet tracking.'
        ),
        'jd_text': (
            'Machine Learning Engineer role requiring Python engineering, '
            'ML foundations, PyTorch/TensorFlow, deployment, '
            'SQL pipelines, and cloud experience.'
        ),
        # Every requirement is a gap: 0.
        'matches': [],
        'gaps': [
            {'skill': 'Python', 'importance': 'required', 'severity': 'critical'},
            {'skill': 'PyTorch', 'importance': 'required', 'severity': 'critical'},
            {'skill': 'Model deployment', 'importance': 'required', 'severity': 'critical'},
            {'skill': 'Cloud', 'importance': 'required', 'severity': 'moderate'},
        ],
        'expected_score': 0,
    },
]


class _FakeMessage:
    def __init__(self, content):
        self.content = content


class _FakeChoice:
    def __init__(self, content):
        self.message = _FakeMessage(content)


class _FakeCompletionResponse:
    """Mock for Groq chat.completions.create() response"""
    def __init__(self, content):
        self.choices = [_FakeChoice(content)]


class _FakeGroqClient:
    """Mock for Groq client"""
    class _Completions:
        def __init__(self, text):
            self._text = text

        def create(self, model, messages, **kwargs):
            return _FakeCompletionResponse(self._text)

    def __init__(self, text):
        self.chat = type('obj', (object,), {'completions': self._Completions(text)})()


def _token_from_redirect_url(url):
    """Pull the token out of a '/result/<token>/' redirect location."""
    return url.rstrip('/').rsplit('/', 1)[-1]


def _fake_json_result(sample=None, **extra):
    """The JSON the fake model returns: a sample's classifications, or a default.

    No score is included, because the model isn't asked for one: the view
    computes it from these classifications. `extra` adds or overrides keys.
    """
    if sample is None:
        # SQL strong required (3 of 3) + a preferred gap (0 of 1) = 75.
        matches = [{'skill': 'SQL', 'importance': 'required', 'confidence': 'strong',
                    'how': 'Prior analytics experience includes SQL usage'}]
        gaps = [{'skill': 'Example gap', 'importance': 'preferred', 'severity': 'minor'}]
        label = 'default'
    else:
        matches, gaps, label = sample['matches'], sample['gaps'], sample['name']
    return json.dumps({'summary': f'{label} test summary', 'gaps': gaps, 'matches': matches, **extra})


class AnalyzeViewTests(TestCase):
    def test_sample_round_trip(self):
        for sample in SAMPLE_ANALYSES:
            fake_text = _fake_json_result(sample)
            with patch('analyzer.views.groq_client', _FakeGroqClient(fake_text)):
                response = self.client.post(
                    reverse('analyze'),
                    {
                        'job_title': sample['job_title'],
                        'cv_text': sample['cv_text'],
                        'jd_text': sample['jd_text'],
                    },
                    follow=True,
                )

            self.assertEqual(response.redirect_chain[0][1], 302)
            self.assertTrue(response.redirect_chain[0][0].startswith('/result/'))

            analysis = response.context['analysis']
            self.assertEqual(analysis.job_title, sample['job_title'])
            self.assertEqual(analysis.status, 'complete')
            self.assertEqual(analysis.match_score, sample['expected_score'])
            self.assertEqual(analysis.cv_text, sample['cv_text'])
            self.assertEqual(analysis.jd_text, sample['jd_text'])
            self.assertIn('summary', analysis.result)

    def test_expired_token_redirects(self):
        response = self.client.get(reverse('analyze_results', kwargs={'token': 'does-not-exist'}))
        self.assertRedirects(response, reverse('analyze'))

    def test_other_session_blocked(self):
        sample = SAMPLE_ANALYSES[0]
        fake_text = _fake_json_result(sample)
        with patch('analyzer.views.groq_client', _FakeGroqClient(fake_text)):
            post_response = self.client.post(
                reverse('analyze'),
                {
                    'job_title': sample['job_title'],
                    'cv_text': sample['cv_text'],
                    'jd_text': sample['jd_text'],
                },
            )

        other_browser = Client()
        response = other_browser.get(post_response.url)
        self.assertRedirects(response, reverse('analyze'))

    def test_refresh_skips_llm(self):
        sample = SAMPLE_ANALYSES[0]
        fake_text = _fake_json_result(sample)
        fake_client = _FakeGroqClient(fake_text)

        with patch('analyzer.views.groq_client', fake_client) as mock_client, \
                patch.object(mock_client.chat.completions, 'create', wraps=mock_client.chat.completions.create) as create_spy:
            post_response = self.client.post(
                reverse('analyze'),
                {
                    'job_title': sample['job_title'],
                    'cv_text': sample['cv_text'],
                    'jd_text': sample['jd_text'],
                },
            )
            results_url = post_response.url
            self.client.get(results_url)
            self.client.get(results_url)

        self.assertEqual(create_spy.call_count, 1)

    def test_malformed_json(self):
        with patch('analyzer.views.groq_client', _FakeGroqClient('not valid json')):
            response = self.client.post(
                reverse('analyze'),
                {
                    'job_title': 'Broken JSON case',
                    'cv_text': 'cv',
                    'jd_text': 'jd',
                },
                follow=True,
            )

        self.assertEqual(response.redirect_chain[0][1], 302)
        analysis = response.context['analysis']
        self.assertEqual(analysis.status, 'failed')
        self.assertEqual(analysis.result['error'], 'bad_response')
        self.assertFalse(GapAnalysis.objects.exists())

    def test_oversized_input(self):
        from analyzer.views import MAX_INPUT_CHARS

        with patch('analyzer.views.groq_client', _FakeGroqClient('')) as mock_client, \
                patch.object(mock_client.chat.completions, 'create', wraps=mock_client.chat.completions.create) as create_spy:
            response = self.client.post(
                reverse('analyze'),
                {
                    'job_title': 'Too long',
                    'cv_text': 'x' * (MAX_INPUT_CHARS + 1),
                    'jd_text': 'jd',
                },
                follow=True,
            )

        self.assertEqual(create_spy.call_count, 0)
        analysis = response.context['analysis']
        self.assertEqual(analysis.status, 'failed')
        self.assertEqual(analysis.result['error'], 'input_too_long')
        self.assertEqual(len(analysis.cv_text), MAX_INPUT_CHARS)

    def test_concurrent_submissions(self):
        sample_a, sample_b = SAMPLE_ANALYSES[0], SAMPLE_ANALYSES[1]

        with patch('analyzer.views.groq_client', _FakeGroqClient(_fake_json_result(sample_a))):
            response_a = self.client.post(
                reverse('analyze'),
                {
                    'job_title': sample_a['job_title'],
                    'cv_text': sample_a['cv_text'],
                    'jd_text': sample_a['jd_text'],
                },
            )

        with patch('analyzer.views.groq_client', _FakeGroqClient(_fake_json_result(sample_b))):
            response_b = self.client.post(
                reverse('analyze'),
                {
                    'job_title': sample_b['job_title'],
                    'cv_text': sample_b['cv_text'],
                    'jd_text': sample_b['jd_text'],
                },
            )

        self.assertNotEqual(response_a.url, response_b.url)

        page_a = self.client.get(response_a.url)
        page_b = self.client.get(response_b.url)

        self.assertEqual(page_a.context['analysis'].job_title, sample_a['job_title'])
        self.assertEqual(page_a.context['analysis'].match_score, sample_a['expected_score'])
        self.assertEqual(page_b.context['analysis'].job_title, sample_b['job_title'])
        self.assertEqual(page_b.context['analysis'].match_score, sample_b['expected_score'])

    def test_model_score_ignored(self):
        """A score the model adds on its own is replaced by the computed one."""
        with patch('analyzer.views.groq_client', _FakeGroqClient(_fake_json_result(match_score=150))):
            response = self.client.post(
                reverse('analyze'),
                {'job_title': 'Model score', 'cv_text': 'cv', 'jd_text': 'jd'},
                follow=True,
            )

        analysis = response.context['analysis']
        self.assertEqual(analysis.status, 'complete')
        self.assertEqual(analysis.match_score, 75)
        self.assertEqual(analysis.result['match_score'], 75)

    def test_nothing_to_compare(self):
        """Empty gaps and matches give no score rather than a misleading 0%."""
        with patch('analyzer.views.groq_client', _FakeGroqClient(json.dumps({'summary': 's', 'gaps': [], 'matches': []}))):
            response = self.client.post(
                reverse('analyze'),
                {'job_title': 'Empty', 'cv_text': 'cv', 'jd_text': 'jd'},
                follow=True,
            )

        analysis = response.context['analysis']
        self.assertEqual(analysis.status, 'complete')
        self.assertIsNone(analysis.match_score)

    def test_temperature_zero(self):
        fake = _FakeGroqClient(_fake_json_result())
        with patch('analyzer.views.groq_client', fake), \
                patch.object(fake.chat.completions, 'create', wraps=fake.chat.completions.create) as spy:
            self.client.post(reverse('analyze'), {'cv_text': 'cv', 'jd_text': 'jd'})

        self.assertEqual(spy.call_args.kwargs['temperature'], 0)

    def test_missing_api_key(self):
        with patch('analyzer.views.groq_client', None):
            response = self.client.post(
                reverse('analyze'),
                {'job_title': 'No key', 'cv_text': 'cv', 'jd_text': 'jd'},
                follow=True,
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['analysis'].status, 'failed')
        self.assertEqual(response.context['analysis'].result['error'], 'not_configured')
        self.assertNotContains(response, 'GROQ_API_KEY')


class OwnershipTests(TestCase):
    """Saved reports hold personal data, so every route must be owner-only."""

    def setUp(self):
        self.owner = User.objects.create_user(username='owner', password='pw12345')
        self.other = User.objects.create_user(username='other', password='pw12345')
        self.analysis = GapAnalysis.objects.create(
            user=self.owner, cv_text='owner cv', jd_text='owner jd',
            job_title='Owner role', status='complete', result={'summary': 's'},
            match_score=70,
        )

    def test_owner_can_view(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse('results', kwargs={'pk': self.analysis.pk}))
        self.assertEqual(response.status_code, 200)

    def test_other_user_404(self):
        self.client.force_login(self.other)
        response = self.client.get(reverse('results', kwargs={'pk': self.analysis.pk}))
        self.assertEqual(response.status_code, 404)

    def test_anonymous_redirected(self):
        url = reverse('results', kwargs={'pk': self.analysis.pk})
        response = self.client.get(url)
        self.assertRedirects(response, f"{reverse('account_login')}?next={url}", fetch_redirect_response=False)

    def test_history_own_only(self):
        GapAnalysis.objects.create(
            user=self.other, cv_text='cv', jd_text='jd', job_title='Other role',
            status='complete', result={},
        )
        self.client.force_login(self.owner)
        response = self.client.get(reverse('history'))
        self.assertEqual(list(response.context['analyses']), [self.analysis])

    def test_history_login_required(self):
        response = self.client.get(reverse('history'))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('account_login'), response.url)

    def test_save_login_required(self):
        response = self.client.post(reverse('save_analysis'), {'token': 'anything'})
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('account_login'), response.url)
        self.assertEqual(GapAnalysis.objects.count(), 1)


class SaveAnalysisViewTests(TestCase):
    """Saving reads everything from the server-side cache; only a token is posted."""

    def setUp(self):
        self.user = User.objects.create_user(username='tester', password='a-long-test-password')
        self.sample = SAMPLE_ANALYSES[0]

    def _run(self, client=None, response_text=None):
        client = client or self.client
        text = response_text or _fake_json_result(self.sample)
        with patch('analyzer.views.groq_client', _FakeGroqClient(text)):
            response = client.post(reverse('analyze'), {
                'job_title': self.sample['job_title'],
                'cv_text': self.sample['cv_text'],
                'jd_text': self.sample['jd_text'],
            })
        return _token_from_redirect_url(response.url)

    def test_save_persists(self):
        self.client.force_login(self.user)
        token = self._run()

        response = self.client.post(reverse('save_analysis'), {'token': token})

        obj = GapAnalysis.objects.get()
        self.assertRedirects(response, reverse('results', kwargs={'pk': obj.pk}))
        self.assertEqual(obj.user, self.user)
        self.assertEqual(obj.cv_text, self.sample['cv_text'])
        self.assertEqual(obj.jd_text, self.sample['jd_text'])
        self.assertEqual(obj.match_score, self.sample['expected_score'])

    def test_tampered_fields_ignored(self):
        """Fields posted alongside the token must not reach the database."""
        self.client.force_login(self.user)
        token = self._run()

        self.client.post(reverse('save_analysis'), {
            'token': token,
            'match_score': '100',
            'result_json': json.dumps({'summary': 'forged'}),
            'cv_text': 'forged cv',
        })

        obj = GapAnalysis.objects.get()
        self.assertEqual(obj.match_score, self.sample['expected_score'])
        self.assertNotEqual(obj.result.get('summary'), 'forged')
        self.assertEqual(obj.cv_text, self.sample['cv_text'])

    def test_other_users_token_rejected(self):
        """A token from another browser session can't be saved by someone else."""
        token = self._run(client=Client())

        self.client.force_login(self.user)
        response = self.client.post(reverse('save_analysis'), {'token': token})

        self.assertRedirects(response, reverse('analyze'))
        self.assertFalse(GapAnalysis.objects.exists())

    def test_unknown_token_rejected(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse('save_analysis'), {'token': 'does-not-exist'})
        self.assertRedirects(response, reverse('analyze'))
        self.assertFalse(GapAnalysis.objects.exists())

    def test_failed_analysis_not_saved(self):
        self.client.force_login(self.user)
        token = self._run(response_text='not valid json')

        self.client.post(reverse('save_analysis'), {'token': token})

        self.assertFalse(GapAnalysis.objects.exists())

    def test_double_save_creates_one_row(self):
        self.client.force_login(self.user)
        token = self._run()

        self.client.post(reverse('save_analysis'), {'token': token})
        self.client.post(reverse('save_analysis'), {'token': token})

        self.assertEqual(GapAnalysis.objects.count(), 1)

    def test_save_after_logging_in(self):
        """Run anonymously, log in, then save: login rotates the session key."""
        token = self._run()

        self.client.post(reverse('account_login'), {
            'login': 'tester', 'password': 'a-long-test-password',
        })
        self.assertEqual(self.client.get(reverse('history')).status_code, 200)

        response = self.client.post(reverse('save_analysis'), {'token': token})

        obj = GapAnalysis.objects.get()
        self.assertRedirects(response, reverse('results', kwargs={'pk': obj.pk}))
        self.assertEqual(obj.user, self.user)

    def test_save_requires_post(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('save_analysis'))
        self.assertEqual(response.status_code, 405)


def _make_pdf(text):
    """Build a minimal one-page PDF containing `text`, for upload tests."""
    content = f'BT /F1 12 Tf 72 720 Td ({text}) Tj ET'.encode()
    objects = [
        b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R '
        b'/Resources << /Font << /F1 5 0 R >> >> >>',
        b'<< /Length %d >>\nstream\n' % len(content) + content + b'\nendstream',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
    ]
    out = b'%PDF-1.4\n'
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b'%d 0 obj\n' % number + body + b'\nendobj\n'
    xref_at = len(out)
    out += b'xref\n0 %d\n0000000000 65535 f \n' % (len(objects) + 1)
    for offset in offsets:
        out += b'%010d 00000 n \n' % offset
    out += b'trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n' % (len(objects) + 1, xref_at)
    return out


def _make_docx(*paragraphs, table_row=None):
    from docx import Document

    document = Document()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    if table_row:
        table = document.add_table(rows=1, cols=len(table_row))
        for cell, value in zip(table.rows[0].cells, table_row):
            cell.text = value
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


class CvUploadTests(TestCase):
    """An uploaded CV file is turned into text and used in place of pasted text."""

    def _post(self, upload, cv_text=''):
        fake = _FakeGroqClient(_fake_json_result())
        with patch('analyzer.views.groq_client', fake), \
                patch.object(fake.chat.completions, 'create', wraps=fake.chat.completions.create) as spy:
            response = self.client.post(reverse('analyze'), {
                'job_title': 'Analyst', 'cv_text': cv_text, 'jd_text': 'Requires SQL',
                'cv_file': upload,
            })
        return response, spy

    def _cached_cv(self, response):
        return cache.get(f'analysis:{_token_from_redirect_url(response.url)}')['cv_text']

    def test_pdf_upload(self):
        upload = SimpleUploadedFile('cv.pdf', _make_pdf('Senior SQL Analyst'), content_type='application/pdf')
        response, _ = self._post(upload)
        self.assertEqual(response.status_code, 302)
        self.assertIn('Senior SQL Analyst', self._cached_cv(response))

    def test_docx_upload_includes_tables(self):
        data = _make_docx('Jane Doe', 'Built Power BI dashboards', table_row=['Python', '5 years'])
        upload = SimpleUploadedFile('cv.docx', data)
        response, _ = self._post(upload)
        cv = self._cached_cv(response)
        self.assertIn('Built Power BI dashboards', cv)
        self.assertIn('Python | 5 years', cv)

    def test_txt_upload(self):
        upload = SimpleUploadedFile('cv.txt', 'Skills: SQL, dbt'.encode())
        response, _ = self._post(upload)
        self.assertEqual(self._cached_cv(response), 'Skills: SQL, dbt')

    def test_file_replaces_pasted_text(self):
        upload = SimpleUploadedFile('cv.txt', b'From the file')
        response, _ = self._post(upload, cv_text='From the textarea')
        self.assertEqual(self._cached_cv(response), 'From the file')

    def test_unsupported_type_rejected(self):
        response, spy = self._post(SimpleUploadedFile('cv.exe', b'MZ...'))
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, 'Upload a PDF', status_code=400)
        self.assertEqual(spy.call_count, 0)

    def test_corrupt_pdf_rejected(self):
        response, spy = self._post(SimpleUploadedFile('cv.pdf', b'not really a pdf'))
        self.assertContains(response, 'PDF could not be read', status_code=400)
        self.assertEqual(spy.call_count, 0)

    def test_corrupt_docx_rejected(self):
        response, _ = self._post(SimpleUploadedFile('cv.docx', b'not a zip'))
        self.assertContains(response, 'Word file could not be read', status_code=400)

    def test_empty_text_rejected(self):
        response, _ = self._post(SimpleUploadedFile('cv.txt', b'   \n  '))
        self.assertContains(response, 'No text could be read', status_code=400)

    def test_oversized_file_rejected(self):
        with patch('analyzer.uploads.MAX_UPLOAD_BYTES', 10):
            response, spy = self._post(SimpleUploadedFile('cv.txt', b'x' * 11))
        self.assertContains(response, 'Files must be under', status_code=400)
        self.assertEqual(spy.call_count, 0)

    def test_missing_cv_rejected(self):
        response = self.client.post(reverse('analyze'), {'cv_text': '  ', 'jd_text': 'Requires SQL'})
        self.assertContains(response, 'Add your CV', status_code=400)

    def test_form_keeps_values_on_error(self):
        response, _ = self._post(SimpleUploadedFile('cv.exe', b'x'), cv_text='')
        self.assertContains(response, 'Requires SQL', status_code=400)
        self.assertContains(response, 'value="Analyst"', status_code=400)


@override_settings(ANALYSIS_RATE_LIMITS={'user': (2, 3600), 'anonymous': (1, 3600)})
class RateLimitTests(TestCase):
    def _post(self, client=None, cv='cv text', **extra):
        client = client or self.client
        fake = _FakeGroqClient(_fake_json_result())
        with patch('analyzer.views.groq_client', fake), \
                patch.object(fake.chat.completions, 'create', wraps=fake.chat.completions.create) as spy:
            response = client.post(reverse('analyze'), {'cv_text': cv, 'jd_text': 'jd text'}, **extra)
        return response, spy.call_count

    def test_anonymous_limit(self):
        first, _ = self._post()
        second, calls = self._post()
        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 429)
        self.assertContains(second, 'analysis limit', status_code=429)
        self.assertEqual(calls, 0)

    def test_user_limit_is_per_account(self):
        user = User.objects.create_user(username='a', password='pw12345')
        self.client.force_login(user)
        self.assertEqual(self._post()[0].status_code, 302)
        self.assertEqual(self._post()[0].status_code, 302)
        self.assertEqual(self._post()[0].status_code, 429)

        other = Client()
        other.force_login(User.objects.create_user(username='b', password='pw12345'))
        self.assertEqual(self._post(client=other)[0].status_code, 302)

    def test_rejected_input_not_counted(self):
        """Requests that never reach the model shouldn't use up the quota."""
        from analyzer.views import MAX_INPUT_CHARS

        self._post(cv='x' * (MAX_INPUT_CHARS + 1))
        self.client.post(reverse('analyze'), {'cv_text': '', 'jd_text': 'jd'})
        self.assertEqual(self._post()[0].status_code, 302)

    def test_proxy_header_ignored_by_default(self):
        """Without the trust setting, a forged X-Real-IP can't dodge the limit."""
        self._post(HTTP_X_REAL_IP='1.1.1.1')
        response, _ = self._post(HTTP_X_REAL_IP='2.2.2.2')
        self.assertEqual(response.status_code, 429)

    def test_proxy_header_trusted_when_enabled(self):
        with self.settings(RATELIMIT_TRUST_PROXY_HEADER=True):
            request = RequestFactory().get('/', HTTP_X_REAL_IP='203.0.113.9', REMOTE_ADDR='10.0.0.1')
            self.assertEqual(client_ip(request), '203.0.113.9')


def _extraction_report(cv, extracted, missing):
    """Show the input beside what the model would actually receive.

    Everything the extractor drops is invisible to the analysis, so a failure
    here is only useful if it shows what got through.
    """
    lines = cv.strip().split('\n')
    kept = round(100 * len(extracted) / len(cv)) if cv else 0
    numbered = '\n'.join(f'  {i:>2} | {line}' for i, line in enumerate(lines, 1))
    dropped = '\n'.join(f'  - {fragment!r}' for fragment in missing)
    return (
        f'\n\nThe CV extractor dropped content the model needs.\n'
        f"{'=' * 72}\n"
        f'INPUT ({len(lines)} lines, {len(cv)} chars)\n'
        f'{numbered}\n'
        f"{'-' * 72}\n"
        f'SENT TO THE MODEL ({len(extracted)} chars, {kept}% of input)\n'
        f"  {extracted or '(nothing survived)'}\n"
        f"{'-' * 72}\n"
        f'MISSING ({len(missing)})\n'
        f'{dropped}\n'
        f"{'=' * 72}"
    )


class ExtractCvSummaryTests(SimpleTestCase):
    """`extract_cv_summary` trims the CV before the model call, so anything it
    drops can never be matched against the JD. These pin what has to survive."""

    def assertSurvives(self, cv, *fragments):
        extracted = extract_cv_summary(cv)
        missing = [f for f in fragments if f.lower() not in extracted.lower()]
        if missing:
            self.fail(_extraction_report(cv, extracted, missing))
        return extracted

    def test_prose_not_header(self):
        """A sentence that mentions 'experience' is content, not a header."""
        cv = (
            'Jane Doe\n'
            'Senior Data Analyst with 5 years of experience building dashboards.\n'
            'Cut reporting time by 40%.'
        )
        self.assertSurvives(cv, '5 years', 'Senior Data Analyst')

    def test_header_substring(self):
        """'framework' and 'network' contain 'work' but are not headers."""
        cv = (
            'Jane Doe\n'
            'Built reporting frameworks used by 200+ staff.\n'
            'Designed network monitoring dashboards.\n'
            'Worked with stakeholders across three business units.'
        )
        self.assertSurvives(cv, 'frameworks', 'network', 'stakeholders')

    def test_skip_substring(self):
        """'applying' contains 'apply', but is not application boilerplate."""
        cv = (
            'Jane Doe\n'
            'Applying machine learning to demand forecasting.\n'
            'Owned the churn model end to end.'
        )
        self.assertSurvives(cv, 'machine learning')

    def test_no_headers(self):
        """Unsectioned CVs fall in the default bucket, which is capped short."""
        cv = (
            'Reduced monthly close from 10 days to 4.\n'
            'Automated the weekly KPI pack in Python.\n'
            'Migrated legacy reports to Power BI.\n'
            'Introduced dbt tests across 40 models.\n'
            'Cut cloud spend by 18% through query tuning.\n'
            'Mentored two junior analysts.\n'
            'Presented quarterly results to the exec team.\n'
            'Owned the customer churn model end to end.'
        )
        self.assertSurvives(cv, 'quarterly results', 'churn model')

    def test_bullet_not_header(self):
        """'- Worked with designers' starts with the 'work' stem but is a bullet, not a heading."""
        cv = (
            'EXPERIENCE\n'
            '- Worked with designers in Figma\n'
            'SKILLS\n'
            '- Python'
        )
        extracted = self.assertSurvives(cv, 'Worked with designers', 'Python')
        self.assertIn('Experience: - Worked with designers', extracted)
        self.assertIn('Skills: - Python', extracted)

    def test_headers_route(self):
        """The behaviour the extractor was written for must keep working."""
        cv = (
            'PROFILE\n'
            'Analyst delivering commercial insight.\n'
            'SKILLS\n'
            'SQL\n'
            'Python\n'
            'Tableau'
        )
        extracted = self.assertSurvives(cv, 'SQL', 'Python', 'Tableau')
        self.assertIn('Skills:', extracted)


class ExtractJdSummaryTests(SimpleTestCase):
    def test_sections_routed(self):
        jd = (
            'Requirements\n'
            'Strong SQL\n'
            'Python for analysis\n'
            'Nice to have\n'
            'dbt experience\n'
            'Join our friendly team today'
        )
        extracted = extract_jd_summary(jd)
        self.assertIn('Requires: Strong SQL Python for analysis', extracted)
        self.assertIn('Nice-to-have: dbt experience', extracted)
        self.assertNotIn('friendly team', extracted)

    def test_responsibilities_kept(self):
        jd = 'Responsibilities\nBuild weekly KPI dashboards\nRequirements\nSQL'
        extracted = extract_jd_summary(jd)
        self.assertIn('Responsibilities: Build weekly KPI dashboards', extracted)
        self.assertIn('Requires: SQL', extracted)

    @staticmethod
    def _section(extracted, label):
        """The text of one labelled section of the extractor's output."""
        labels = ['Requires:', 'Responsibilities:', 'Nice-to-have:']
        start = extracted.index(label) + len(label)
        ends = [extracted.find(other, start) for other in labels if other != label]
        ends = [end for end in ends if end != -1]
        return extracted[start:min(ends) if ends else len(extracted)]

    def test_bullet_keyword_not_header(self):
        """'ideally' starts with the 'ideal' stem, but a bullet is never a heading.

        This JD once lost its SQL line and had tests, Git and communication
        filed as nice-to-haves.
        """
        jd = (
            'Requirements\n'
            '- 1+ years of commercial Python experience\n'
            '- Good SQL skills, ideally PostgreSQL\n'
            '- Writing automated tests (pytest or unittest)\n'
            '- Version control with Git\n'
            '- Clear communication with non-technical colleagues\n'
            'Nice to have\n'
            '- Docker\n'
            '- Must have a driving licence'
        )
        extracted = extract_jd_summary(jd)
        requires = self._section(extracted, 'Requires:')
        nice = self._section(extracted, 'Nice-to-have:')

        for item in ('Good SQL skills', 'automated tests', 'Version control', 'Clear communication'):
            self.assertIn(item, requires)
        self.assertIn('Docker', nice)
        self.assertIn('driving licence', nice)
        self.assertNotIn('Version control', nice)

    def test_unbulleted_keyword_not_header(self):
        """Pasted JDs often lose their bullets; a keyword late in a line still isn't a heading."""
        jd = (
            'Requirements\n'
            'Good SQL skills, ideally PostgreSQL\n'
            'Version control with Git\n'
            'Nice to have\n'
            'Docker'
        )
        extracted = extract_jd_summary(jd)
        self.assertIn('Good SQL skills', self._section(extracted, 'Requires:'))
        self.assertIn('Version control', self._section(extracted, 'Requires:'))

    def test_real_headings_route(self):
        """Headings that lead with their keyword must keep working."""
        jd = (
            'Must have:\n'
            '1. Python\n'
            'Key responsibilities\n'
            '2) Build APIs\n'
            'Ideally you will have\n'
            '* Docker'
        )
        extracted = extract_jd_summary(jd)
        self.assertIn('Python', self._section(extracted, 'Requires:'))
        self.assertIn('Build APIs', self._section(extracted, 'Responsibilities:'))
        self.assertIn('Docker', self._section(extracted, 'Nice-to-have:'))


class ParseJsonResponseTests(SimpleTestCase):
    def test_plain_json(self):
        self.assertEqual(parse_json_response('{"match_score": 50}'), {'match_score': 50})

    def test_code_fence(self):
        self.assertEqual(parse_json_response('```json\n{"a": 1}\n```'), {'a': 1})

    def test_prose_wrapped(self):
        self.assertEqual(parse_json_response('Here you go: {"a": 1} Hope that helps.'), {'a': 1})

    def test_response_object(self):
        class _Msg:
            content = '{"a": 1}'

        class _Choice:
            message = _Msg()

        class _Resp:
            text = None
            choices = [_Choice()]

        self.assertEqual(parse_json_response(_Resp()), {'a': 1})

    def test_invalid_json(self):
        with self.assertRaises(json.JSONDecodeError):
            parse_json_response('not json at all')

    def test_empty_response(self):
        with self.assertRaises(ValueError):
            parse_json_response('   ')


def _match(skill, confidence='strong', importance='required'):
    return {'skill': skill, 'confidence': confidence, 'importance': importance}


def _gap(skill, importance='required'):
    return {'skill': skill, 'importance': importance}


class ComputeMatchScoreTests(SimpleTestCase):
    def test_all_strong_matches(self):
        result = {'matches': [_match('SQL'), _match('Excel')], 'gaps': []}
        self.assertEqual(compute_match_score(result), 100)

    def test_all_gaps(self):
        result = {'matches': [], 'gaps': [_gap('SQL'), _gap('Docker')]}
        self.assertEqual(compute_match_score(result), 0)

    def test_weighted_mix(self):
        # Earned: SQL 3*1.0 + Excel 3*0.5 + dbt 1*0 = 4.5 of 3+3+1 = 7 -> 64.
        result = {
            'matches': [_match('SQL'), _match('Excel', confidence='partial')],
            'gaps': [_gap('dbt', importance='preferred')],
        }
        self.assertEqual(compute_match_score(result), 64)

    def test_required_outweighs_preferred(self):
        missing_required = {'matches': [_match('dbt', importance='preferred')], 'gaps': [_gap('SQL')]}
        missing_preferred = {'matches': [_match('SQL')], 'gaps': [_gap('dbt', importance='preferred')]}
        self.assertEqual(compute_match_score(missing_required), 25)
        self.assertEqual(compute_match_score(missing_preferred), 75)

    def test_same_input_same_score(self):
        result = {'matches': [_match('SQL', 'partial')], 'gaps': [_gap('Python')]}
        self.assertEqual({compute_match_score(result) for _ in range(5)}, {25})

    def test_duplicate_skill_counted_once(self):
        """A skill listed as both a match and a gap counts once, at its best coverage."""
        result = {'matches': [_match('SQL'), _match('sql ')], 'gaps': [_gap('SQL'), _gap('Docker')]}
        self.assertEqual(compute_match_score(result), 50)

    def test_labels_case_insensitive(self):
        result = {'matches': [_match('SQL', confidence='Strong', importance='REQUIRED')],
                  'gaps': [_gap('dbt', importance='Preferred')]}
        self.assertEqual(compute_match_score(result), 75)

    def test_unknown_labels_use_defaults(self):
        # Unknown importance weighs 2; unknown confidence earns half credit.
        result = {'matches': [_match('SQL', confidence='very', importance='mandatory')], 'gaps': []}
        self.assertEqual(compute_match_score(result), 50)

    def test_nothing_to_score(self):
        for result in ({}, {'matches': [], 'gaps': []}, None, 'text', {'matches': None, 'gaps': 'x'}):
            with self.subTest(result=result):
                self.assertIsNone(compute_match_score(result))

    def test_malformed_items_skipped(self):
        result = {'matches': ['SQL', None, {'confidence': 'strong'}, _match('Excel')], 'gaps': [42]}
        self.assertEqual(compute_match_score(result), 100)


class _RaisingGroqClient:
    """Fake Groq client whose create() raises the given exception."""
    def __init__(self, exc):
        exc_to_raise = exc

        class _Completions:
            def create(self, **kwargs):
                raise exc_to_raise

        self.chat = type('obj', (object,), {'completions': _Completions()})()


_GROQ_REQUEST = httpx.Request('POST', 'https://api.groq.com/openai/v1/chat/completions')


def _groq_status_error(cls, status, message):
    response = httpx.Response(status, request=_GROQ_REQUEST)
    return cls(message, response=response, body=None)


# Each case is a real analysis request, so the anonymous limit of 5 would cut
# the table of cases short.
@override_settings(ANALYSIS_RATE_LIMITS={'user': (100, 3600), 'anonymous': (100, 3600)})
class ModelErrorTests(TestCase):
    """Model failures show a friendly message and never the raw error text."""

    def _analyze(self, client):
        with patch('analyzer.views.groq_client', client):
            return self.client.post(
                reverse('analyze'),
                {'job_title': 'Errors', 'cv_text': 'cv', 'jd_text': 'jd'},
                follow=True,
            )

    def test_errors_mapped(self):
        cases = [
            ('timeout', groq.APITimeoutError(request=_GROQ_REQUEST)),
            ('unavailable', groq.APIConnectionError(request=_GROQ_REQUEST)),
            ('busy', _groq_status_error(groq.RateLimitError, 429, "Error code: 429 - {'error': 'tokens per day'}")),
            ('too_long', _groq_status_error(groq.BadRequestError, 400, "Error code: 400 - {'code': 'context_length_exceeded'}")),
            ('unavailable', _groq_status_error(groq.InternalServerError, 503, 'Error code: 503 - upstream')),
            ('unexpected', _groq_status_error(groq.AuthenticationError, 401, 'Error code: 401 - invalid api key')),
            ('unexpected', RuntimeError('Traceback detail that must stay private')),
        ]
        from analyzer.views import ERROR_MESSAGES

        for code, exc in cases:
            with self.subTest(code=code, exc=type(exc).__name__):
                response = self._analyze(_RaisingGroqClient(exc))
                analysis = response.context['analysis']
                self.assertEqual(analysis.status, 'failed')
                self.assertEqual(analysis.result['error'], code)
                # The page HTML-escapes the message (couldn't -> couldn&#x27;t).
                self.assertContains(response, escape(ERROR_MESSAGES[code]))
                self.assertNotContains(response, 'Error code')
                self.assertNotContains(response, 'Traceback')

    def test_non_object_json(self):
        response = self._analyze(_FakeGroqClient('[1, 2, 3]'))
        self.assertEqual(response.context['analysis'].result['error'], 'bad_response')

    def test_empty_reply(self):
        response = self._analyze(_FakeGroqClient(''))
        self.assertEqual(response.context['analysis'].result['error'], 'bad_response')

    def test_truncated_reply(self):
        """A reply cut off at the token limit is reported as too long, not as bad JSON."""
        fake = _FakeGroqClient('{"summary": "cut off mid')
        response_obj = fake.chat.completions.create(model='m', messages=[])
        response_obj.choices[0].finish_reason = 'length'
        fake.chat.completions.create = lambda **kwargs: response_obj

        with self.assertLogs('analyzer.views', level='WARNING') as logs:
            response = self._analyze(fake)

        self.assertEqual(response.context['analysis'].result['error'], 'too_long')
        self.assertIn('truncated', logs.output[0])

    def test_output_token_limit_sent(self):
        from analyzer.views import MAX_COMPLETION_TOKENS
        fake = _FakeGroqClient(_fake_json_result())
        with patch.object(fake.chat.completions, 'create', wraps=fake.chat.completions.create) as spy:
            self._analyze(fake)
        self.assertEqual(spy.call_args.kwargs['max_completion_tokens'], MAX_COMPLETION_TOKENS)

    def test_error_logged(self):
        with self.assertLogs('analyzer.views', level='WARNING') as logs:
            self._analyze(_RaisingGroqClient(groq.APITimeoutError(request=_GROQ_REQUEST)))
        self.assertIn('timeout', logs.output[0])

    def test_client_has_timeout(self):
        from analyzer import views
        self.assertEqual(views.GROQ_TIMEOUT_SECONDS, 30)
        client = views.Groq(api_key='test', timeout=views.GROQ_TIMEOUT_SECONDS,
                            max_retries=views.GROQ_MAX_RETRIES)
        self.assertEqual(client.timeout, 30)
        self.assertEqual(client.max_retries, 1)


class DeleteAnalysisTests(TestCase):
    """Users can delete their own saved reports, and nobody else's."""

    def setUp(self):
        self.owner = User.objects.create_user(username='owner', password='pw12345')
        self.other = User.objects.create_user(username='other', password='pw12345')
        self.analysis = GapAnalysis.objects.create(
            user=self.owner, cv_text='owner cv', jd_text='owner jd',
            job_title='Owner role', status='complete', result={'summary': 's'},
            match_score=70,
        )
        self.url = reverse('delete_analysis', kwargs={'pk': self.analysis.pk})

    def test_owner_deletes(self):
        self.client.force_login(self.owner)
        response = self.client.post(self.url, follow=True)

        self.assertRedirects(response, reverse('history'))
        self.assertContains(response, 'Report deleted.')
        self.assertFalse(GapAnalysis.objects.exists())

    def test_other_user_404(self):
        self.client.force_login(self.other)
        response = self.client.post(self.url)

        self.assertEqual(response.status_code, 404)
        self.assertTrue(GapAnalysis.objects.filter(pk=self.analysis.pk).exists())

    def test_anonymous_redirected(self):
        response = self.client.post(self.url)

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('account_login'), response.url)
        self.assertTrue(GapAnalysis.objects.exists())

    def test_get_does_not_delete(self):
        """A link or prefetch must never delete a report."""
        self.client.force_login(self.owner)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 405)
        self.assertTrue(GapAnalysis.objects.exists())

    def test_missing_report_404(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse('delete_analysis', kwargs={'pk': self.analysis.pk + 1}))
        self.assertEqual(response.status_code, 404)

    def test_button_on_saved_report_only(self):
        self.client.force_login(self.owner)
        saved = self.client.get(reverse('results', kwargs={'pk': self.analysis.pk}))
        self.assertContains(saved, self.url)

        with patch('analyzer.views.groq_client', _FakeGroqClient(_fake_json_result())):
            unsaved = self.client.post(reverse('analyze'), {'cv_text': 'cv', 'jd_text': 'jd'}, follow=True)
        self.assertNotContains(unsaved, 'Delete report')
