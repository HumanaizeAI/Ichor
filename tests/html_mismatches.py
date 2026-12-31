#!/usr/bin/env python3
"""UNRESOLVED malformed-HTML differences from Obscura 0.3.0.

Passing here does not mean the output is right. Each case pins what Ichor prints today
beside the recorded Obscura output, so any change, crash or timeout fails the run.
When a mode matches Obscura, move it to the passing tests and delete it here.
"""
import unittest

from cli import BINARY, execute

CASES = {'implied tbody after thead': {'html': '<table><thead><tr><th>h</thead><tr><td>x</table>',
                               'obscura': {'text': 'h\n\n\n\nx\n'},
                               'ichor': {'text': 'h\n\n\nx\n'}},
 'comments': {'html': '<html><head></head><body>a<!-- c -->b</body></html>',
              'obscura': {'html': '<!DOCTYPE html>\n<html><head></head><body>a<!-- c -->b</body></html>\n'},
              'ichor': {'html': '<!DOCTYPE html>\n<html><head></head><body>ab</body></html>\n'}},
 'space after closing body': {'html': '<html><head></head><body><p>x</body></html> ',
                              'obscura': {'html': '<!DOCTYPE html>\n'
                                                  '<html><head></head><body><p>x </p></body></html>\n'},
                              'ichor': {'html': '<!DOCTYPE html>\n'
                                                '<html><head></head><body><p>x</p> </body></html>\n'}},
 'newline after pre and textarea tags': {'html': '<pre>\nab\n</pre><textarea>\nx</textarea>',
                                         'obscura': {'html': '<!DOCTYPE html>\n'
                                                             '<html><head></head><body><pre>ab\n'
                                                             '</pre><textarea>x</textarea></body></html>\n',
                                                     'markdown': '```\nab\n\n```\n\nx\n'},
                                         'ichor': {'html': '<!DOCTYPE html>\n'
                                                           '<html><head></head><body><pre>\n'
                                                           'ab\n'
                                                           '</pre><textarea>\n'
                                                           'x</textarea></body></html>\n',
                                                   'markdown': '```\n\nab\n\n```\n\nx\n'}},
 'stray closing p': {'html': '<p>a<div>b</div>c</p>',
                     'obscura': {'html': '<!DOCTYPE html>\n'
                                         '<html><head></head><body><p>a</p><div>b</div>c<p></p></body></html>\n'},
                     'ichor': {'html': '<!DOCTYPE html>\n'
                                       '<html><head></head><body><p>a</p><div>b</div>c</body></html>\n'}},
 'nested links': {'html': '<a href="1">x<a href="2">y</a>',
                  'obscura': {'html': '<!DOCTYPE html>\n'
                                      '<html><head></head><body><a href="1">x</a><a '
                                      'href="2">y</a></body></html>\n',
                              'markdown': '[x](1)[y](2)\n'},
                  'ichor': {'html': '<!DOCTYPE html>\n'
                                    '<html><head></head><body><a href="1">x<a '
                                    'href="2">y</a></a></body></html>\n',
                            'markdown': '[x[y](2)](1)\n'}},
 'misnested formatting': {'html': '<b><p>x</b>y</p>',
                          'obscura': {'html': '<!DOCTYPE html>\n'
                                              '<html><head></head><body><b></b><p><b>x</b>y</p></body></html>\n',
                                      'text': 'xy\n',
                                      'markdown': '****\n**x**y\n'},
                          'ichor': {'html': '<!DOCTYPE html>\n'
                                            '<html><head></head><body><b><p>x</p></b>y</body></html>\n',
                                    'text': 'x\ny\n',
                                    'markdown': '**\nx\n\n**y\n'}},
 'iframe content is raw text': {'html': '<iframe src=x><p>f</p></iframe>',
                                'obscura': {'text': '<p>f</p>\n', 'markdown': '<p>f</p>\n'},
                                'ichor': {'text': 'f\n', 'markdown': 'f\n'}},
 'noscript in head is raw text': {'html': '<noscript><img src=n></noscript>',
                                  'obscura': {'html': '<!DOCTYPE html>\n'
                                                      '<html><head><noscript><img '
                                                      'src=n></noscript></head><body></body></html>\n'},
                                  'ichor': {'html': '<!DOCTYPE html>\n'
                                                    '<html><head></head><body><noscript><img '
                                                    'src="n"></noscript></body></html>\n'}},
 'stray text in table': {'html': '<table>stray<tr><td>x</table>',
                         'obscura': {'html': '<!DOCTYPE html>\n'
                                             '<html><head></head><body>stray<table><tbody><tr><td>x</td></tr></tbody></table></body></html>\n',
                                     'text': 'stray\n\n\nx\n',
                                     'markdown': 'stray\n| x |\n'},
                         'ichor': {'html': '<!DOCTYPE html>\n'
                                           '<html><head></head><body><table>stray<tbody><tr><td>x</td></tr></tbody></table></body></html>\n',
                                   'text': 'stray\nx\n',
                                   'markdown': 'stray| x |\n'}},
 'svg name casing': {'html': '<svg viewBox="0 0 1 1"><linearGradient id="g"></linearGradient></svg>',
                     'obscura': {'html': '<!DOCTYPE html>\n'
                                         '<html><head></head><body><svg viewBox="0 0 1 1"><linearGradient '
                                         'id="g"></linearGradient></svg></body></html>\n'},
                     'ichor': {'html': '<!DOCTYPE html>\n'
                                       '<html><head></head><body><svg viewbox="0 0 1 1"><lineargradient '
                                       'id="g"></lineargradient></svg></body></html>\n'}},
 'template before body': {'html': '<template><p>t</p></template><p>x</p>',
                          'obscura': {'html': '<!DOCTYPE html>\n'
                                              '<html><head><template><p>t</p></template></head><body><p>x</p></body></html>\n'},
                          'ichor': {'html': '<!DOCTYPE html>\n'
                                            '<html><head></head><body><template><p>t</p></template><p>x</p></body></html>\n'}}}


class Unresolved(unittest.TestCase):
    maxDiff = None


def add(name, mode, case):
    def test(self):
        run = execute(BINARY, "fetch", "--dump", mode, "-", stdin=case["html"].encode())
        self.assertEqual((run.returncode, run.stderr), (0, b""))
        got = run.stdout.decode()
        self.assertNotEqual(got, case["obscura"][mode], "now matches Obscura: move it to the passing tests")
        self.assertEqual(got, case["ichor"][mode])
    setattr(Unresolved, f"test_{name.replace(' ', '_')}_{mode}", test)


for title, data in CASES.items():
    for dump in data["obscura"]:
        add(title, dump, data)

if __name__ == "__main__":
    unittest.main()
