"""Sphinx configuration for the ReflectorBase documentation."""

project = 'ReflectorBase'
author = 'ReflectorBase community'
copyright = '2026, ReflectorBase community'

extensions = ['myst_parser']
myst_heading_anchors = 3
source_suffix = {'.md': 'markdown'}
exclude_patterns = ['_build']

html_theme = 'sphinx_rtd_theme'
html_title = 'ReflectorBase'
html_static_path = ['_static']
html_css_files = ['custom.css']
