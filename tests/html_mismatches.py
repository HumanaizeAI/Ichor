#!/usr/bin/env python3
"""Malformed-HTML regressions. Every case must print exactly what Obscura 0.3.0 printed for it.

The expected output is recorded, so this runs without Obscura. A new difference belongs in this
file as a failing case until the parser is fixed.
"""
import hashlib
import json
import unittest

from cli import BINARY, execute

CASES = {'implied tbody after thead': {'html': '<table><thead><tr><th>h</thead><tr><td>x</table>',
                               'obscura': {'text': 'h\n\n\n\nx\n'}},
 'comments': {'html': '<html><head></head><body>a<!-- c -->b</body></html>',
              'obscura': {'html': '<!DOCTYPE html>\n<html><head></head><body>a<!-- c -->b</body></html>\n'}},
 'space after closing body': {'html': '<html><head></head><body><p>x</body></html> ',
                              'obscura': {'html': '<!DOCTYPE html>\n'
                                                  '<html><head></head><body><p>x </p></body></html>\n'}},
 'newline after pre and textarea tags': {'html': '<pre>\nab\n</pre><textarea>\nx</textarea>',
                                         'obscura': {'html': '<!DOCTYPE html>\n'
                                                             '<html><head></head><body><pre>ab\n'
                                                             '</pre><textarea>x</textarea></body></html>\n',
                                                     'markdown': '```\nab\n\n```\n\nx\n'}},
 'stray closing p': {'html': '<p>a<div>b</div>c</p>',
                     'obscura': {'html': '<!DOCTYPE html>\n'
                                         '<html><head></head><body><p>a</p><div>b</div>c<p></p></body></html>\n'}},
 'nested links': {'html': '<a href="1">x<a href="2">y</a>',
                  'obscura': {'html': '<!DOCTYPE html>\n'
                                      '<html><head></head><body><a href="1">x</a><a href="2">y</a></body></html>\n',
                              'markdown': '[x](1)[y](2)\n'}},
 'misnested formatting': {'html': '<b><p>x</b>y</p>',
                          'obscura': {'html': '<!DOCTYPE html>\n'
                                              '<html><head></head><body><b></b><p><b>x</b>y</p></body></html>\n',
                                      'text': 'xy\n',
                                      'markdown': '****\n**x**y\n'}},
 'iframe content is raw text': {'html': '<iframe src=x><p>f</p></iframe>',
                                'obscura': {'text': '<p>f</p>\n', 'markdown': '<p>f</p>\n'}},
 'noscript in head is raw text': {'html': '<noscript><img src=n></noscript>',
                                  'obscura': {'html': '<!DOCTYPE html>\n'
                                                      '<html><head><noscript><img '
                                                      'src=n></noscript></head><body></body></html>\n'}},
 'stray text in table': {'html': '<table>stray<tr><td>x</table>',
                         'obscura': {'html': '<!DOCTYPE html>\n'
                                             '<html><head></head><body>stray<table><tbody><tr><td>x</td></tr></tbody></table></body></html>\n',
                                     'text': 'stray\n\n\nx\n',
                                     'markdown': 'stray\n| x |\n'}},
 'svg name casing': {'html': '<svg viewBox="0 0 1 1"><linearGradient id="g"></linearGradient></svg>',
                     'obscura': {'html': '<!DOCTYPE html>\n'
                                         '<html><head></head><body><svg viewBox="0 0 1 1"><linearGradient '
                                         'id="g"></linearGradient></svg></body></html>\n'}},
 'template before body': {'html': '<template><p>t</p></template><p>x</p>',
                          'obscura': {'html': '<!DOCTYPE html>\n'
                                              '<html><head><template><p>t</p></template></head><body><p>x</p></body></html>\n'}},
 'no-break space is trimmed': {'html': '<div>&nbsp;</div><p>x&nbsp;<b> y</b>&nbsp;',
                               'obscura': {'text': 'x\xa0y\n', 'markdown': 'x\xa0** y**\n'}},
 'empty first cell': {'html': '<table><tr><td></td><td>x</table>', 'obscura': {'markdown': '|  | x |\n'}},
 'quirks doctype': {'html': '<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.01 Transitional//EN"><p>a<table></table>',
                    'obscura': {'html': '<!DOCTYPE html>\n'
                                        '<html><head></head><body><p>a<table></table></p></body></html>\n'}},
 'standards doctype': {'html': '<!doctype html><p>a<table></table>',
                       'obscura': {'html': '<!DOCTYPE html>\n'
                                           '<html><head></head><body><p>a</p><table></table></body></html>\n'}},
 'formatting reopens after table': {'html': '<table><b>q<tr><td>x</table>y',
                                    'obscura': {'html': '<!DOCTYPE html>\n'
                                                        '<html><head></head><body><b>q</b><table><tbody><tr><td>x</td></tr></tbody></table><b>y</b></body></html>\n',
                                                'markdown': '**q**\n| x |\n\n**y**\n'}},
 'formatting reopens in plaintext': {'html': '<p><b>x<plaintext>y</p>',
                                     'obscura': {'html': '<!DOCTYPE html>\n'
                                                         '<html><head></head><body><p><b>x</b></p><plaintext><b>y&lt;/p&gt;</b></plaintext></body></html>\n'}},
 'table end in template caption': {'html': '<template><caption>a</table><table>b</table></template>',
                                   'obscura': {'html': '<!DOCTYPE html>\n'
                                                       '<html><head><template><caption>a</caption>b</template></head><body></body></html>\n'}},
 'end tag leaves colgroup': {'html': '<table><colgroup></tbody> <caption>c</table>',
                             'obscura': {'html': '<!DOCTYPE html>\n'
                                                 '<html><head></head><body><table><colgroup></colgroup> '
                                                 '<caption>c</caption></table></body></html>\n'}},
 'unclosed empty noscript': {'html': '<noscript>',
                             'obscura': {'html': '<!DOCTYPE html>\n'
                                                 '<html><head><noscript></noscript></head><body></body></html>\n'}},
 'foreign content breakout': {'html': '<svg><g><p>x</p></g></svg><math><mi><b>y</b></mi></math>',
                              'obscura': {'html': '<!DOCTYPE html>\n'
                                                  '<html><head></head><body><svg><g></g></svg><p>x</p><math><mi><b>y</b></mi></math></body></html>\n'}},
 'cdata only in svg': {'html': '<svg><![CDATA[a<b]]></svg><![CDATA[c]]>',
                       'obscura': {'html': '<!DOCTYPE html>\n'
                                           '<html><head></head><body><svg>a&lt;b</svg><!--[CDATA[c]]--></body></html>\n'}},
 'script hides nested close': {'html': '<script type=x><!--<script></script>--></script>y',
                               'obscura': {'html': '<!DOCTYPE html>\n'
                                                   '<html><head><script '
                                                   'type="x"><!--<script></script>--></script></head><body>y</body></html>\n'}},
 'frameset': {'html': '<frameset><frame src=x><noframes>t<b></noframes></frameset>',
              'obscura': {'html': '<!DOCTYPE html>\n'
                                  '<html><head></head><frameset><frame '
                                  'src="x"><noframes>t<b></noframes></frameset></html>\n',
                          'text': '\n',
                          'markdown': 't<b>\n'}},
 'carriage returns': {'html': '<pre>\r\na\rb&#13;</pre>',
                      'obscura': {'html': '<!DOCTYPE html>\n'
                                          '<html><head></head><body><pre>a\n'
                                          'b\r'
                                          '</pre></body></html>\n'}}}

# The first 19 recorded differences. Their inputs and expected bytes are permanent.
ORIGINAL = [('implied tbody after thead', 'text'),
 ('comments', 'html'),
 ('space after closing body', 'html'),
 ('newline after pre and textarea tags', 'html'),
 ('newline after pre and textarea tags', 'markdown'),
 ('stray closing p', 'html'),
 ('nested links', 'html'),
 ('nested links', 'markdown'),
 ('misnested formatting', 'html'),
 ('misnested formatting', 'text'),
 ('misnested formatting', 'markdown'),
 ('iframe content is raw text', 'text'),
 ('iframe content is raw text', 'markdown'),
 ('noscript in head is raw text', 'html'),
 ('stray text in table', 'html'),
 ('stray text in table', 'text'),
 ('stray text in table', 'markdown'),
 ('svg name casing', 'html'),
 ('template before body', 'html')]
ORIGINAL_SHA256 = "fa7a81dd57f1a53abc5073f7ceeee048a0cb7898fed6fcafc19e8ed26cd213b4"


class HtmlParity(unittest.TestCase):
    maxDiff = None

    def test_original_cases_are_kept(self):
        kept = [[name, mode, CASES[name]["html"], CASES[name]["obscura"][mode]] for name, mode in ORIGINAL]
        self.assertEqual(len(kept), 19)
        self.assertEqual(hashlib.sha256(json.dumps(kept).encode()).hexdigest(), ORIGINAL_SHA256)
        for name, mode in ORIGINAL:
            self.assertTrue(callable(getattr(self, method(name, mode), None)), f"no test for {name} {mode}")


def method(name, mode):
    return f"test_{name.replace(' ', '_').replace('-', '_')}_{mode}"


def add(name, mode, source, want):
    def test(self):
        run = execute(BINARY, "fetch", "--dump", mode, "-", stdin=source.encode())
        self.assertEqual((run.returncode, run.stderr), (0, b""))
        self.assertEqual(run.stdout.decode(), want)
    setattr(HtmlParity, method(name, mode), test)


for title, case in CASES.items():
    for dump, output in case["obscura"].items():
        add(title, dump, case["html"], output)

if __name__ == "__main__":
    unittest.main()
