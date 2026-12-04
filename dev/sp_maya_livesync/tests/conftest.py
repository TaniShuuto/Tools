# -*- coding: utf-8 -*-
"""ソースが maya/ と substance_painter/ に分かれているため、
どのテストからでも両方を import できるように sys.path を整える。"""
import _paths  # noqa: F401  (import 時に sys.path を設定する)
