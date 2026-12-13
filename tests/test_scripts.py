import base64
import hashlib
import itertools
import subprocess
import sys
import textwrap
import zipfile

import jaraco.path
import nbformat
import pytest

from pip_run import deps, scripts


def DALS(str):
    return textwrap.dedent(str).lstrip()


@pytest.mark.network
@pytest.mark.parametrize(
    'shebang, extension, dash',
    itertools.product(('', '#!/usr/bin/env python'), ('', '.py'), ([], ['--'])),
)
def test_pkg_imported(tmp_path, shebang, extension, dash):
    """
    Create a script that loads a package and ensure it runs.
    """
    shebang or extension or dash or pytest.skip('Unable to infer script')
    scriptname = 'script' + extension
    jaraco.path.build(
        {
            scriptname: DALS(
                f"""
                {shebang}
                import sample
                print("Import succeeded")
                """
            )
        },
        tmp_path,
    )
    script = tmp_path / scriptname
    pip_args = ['sampleproject']
    script_args = dash + [str(script)]
    cmd = [sys.executable, '-m', 'pip-run'] + pip_args + script_args

    out = subprocess.check_output(cmd, text=True, encoding='utf-8')
    assert 'Import succeeded' in out


class TestSourceDepsReader:
    def test_reads_files_with_attribute_assignment(self):
        script = textwrap.dedent(
            """
            __requires__=['foo']
            x.a = 'bar'
            """
        )
        assert scripts.DepsReader(script).read() == ['foo']

    def test_duplicate_definition(self):
        script = textwrap.dedent(
            """
            __requires__=['foo']
            __requires__=['bar']
            """
        )
        assert scripts.DepsReader(script).read() == []

    def test_reads_files_with_multiple_assignment(self):
        script = textwrap.dedent(
            """
            __requires__=['foo']
            x, a = [a, x]
            """
        )
        assert scripts.DepsReader(script).read() == ['foo']

    def test_index_url(self):
        script = textwrap.dedent(
            """
            __requires__ = ['foo']
            __index_url__ = 'https://my.private.index/'
            """
        )
        reqs = scripts.DepsReader(script).read()
        assert reqs.index_url == 'https://my.private.index/'

    def test_toml_style(self):
        script = textwrap.dedent(
            """
            #! shebang

            # /// script
            # dependencies = ["foo == 3.1"]
            # ///
            """
        )
        reqs = scripts.DepsReader(script).read()
        assert reqs == ['foo==3.1']

    def test_search_long_parameter(self):
        """
        A parameter that is too long to be a filename should not fail.
        """
        exes = 'x' * 248
        command = f'print("{exes}")'
        params = ['-c', command]
        scripts.DepsReader.search(params)

    @pytest.mark.parametrize(
        'block',
        [
            '# /// script\n# dependencies = []\n# ///\n',
            '# /// script\n# requires-python = ">=3.11"\n# ///\n',
            '# /// script\n# ///\n',
        ],
        ids=['empty-deps', 'omitted-deps', 'empty-block'],
    )
    def test_toml_empty_or_omitted_deps_disables_inference(
        self, block, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(
            scripts.DepsReader,
            'infer',
            lambda self: pytest.fail('unexpected dependency inference'),
        )
        for body in ('import cowsay\n', '__requires__ = ["foo"]\nimport cowsay\n'):
            script = f'{block}{body}'
            reqs = scripts.DepsReader(script).read()
            assert reqs == []
            assert reqs.inferred is False

            path = tmp_path / 'script.py'
            path.write_text(script, encoding='utf-8')
            assert scripts.DepsReader.try_read(path) == []

    def test_non_script_toml_block_falls_back_to_python(self):
        script = textwrap.dedent(
            """
            # /// pyproject
            # dependencies = ["ignored"]
            # ///
            __requires__ = ['foo']
            """
        )
        reqs = scripts.DepsReader(script).read()
        assert reqs == ['foo']
        assert reqs.inferred is False

        no_requires = textwrap.dedent(
            """
            # /// pyproject
            # dependencies = ["ignored"]
            # ///
            import cowsay
            """
        )
        inferred_reqs = scripts.DepsReader(no_requires).read()
        assert inferred_reqs == []
        assert inferred_reqs.inferred is True


class TestNotebookDepsReader:
    @pytest.fixture
    def notebook_factory(self, tmpdir, request):
        class Factory:
            def __init__(self):
                self.nb = nbformat.v4.new_notebook()
                self.path = tmpdir / (request.node.name + '.ipynb')

            @property
            def filename(self):
                return str(self.path)

            def write(self):
                nbformat.write(self.nb, self.filename)

            def add_code(self, code):
                self.nb['cells'].append(nbformat.v4.new_code_cell(code))

            def add_markdown(self, text):
                self.nb['cells'].append(nbformat.v4.new_markdown_cell(text))

        return Factory()

    def test_one_code_block(self, notebook_factory):
        notebook_factory.add_code('__requires__ = ["matplotlib"]')
        notebook_factory.write()
        reqs = scripts.DepsReader.try_read(notebook_factory.path)
        assert reqs == ['matplotlib']

    def test_multiple_code_blocks(self, notebook_factory):
        notebook_factory.add_code('__requires__ = ["matplotlib"]')
        notebook_factory.add_code("import matplotlib")
        notebook_factory.write()
        reqs = scripts.DepsReader.try_read(notebook_factory.path)
        assert reqs == ['matplotlib']

    def test_code_and_markdown(self, notebook_factory):
        notebook_factory.add_code('__requires__ = ["matplotlib"]')
        notebook_factory.add_markdown("Mark this down please")
        notebook_factory.write()
        reqs = scripts.DepsReader.try_read(notebook_factory.path)
        assert reqs == ['matplotlib']

    def test_jupyter_directives(self, notebook_factory):
        notebook_factory.add_code('__requires__ = ["matplotlib"]')
        notebook_factory.add_code("%matplotlib inline\nimport matplotlib")
        notebook_factory.write()
        reqs = scripts.DepsReader.try_read(notebook_factory.path)
        assert reqs == ['matplotlib']

    def test_toml_empty_deps_disables_inference(self, notebook_factory, monkeypatch):
        monkeypatch.setattr(
            scripts.NotebookDepsReader,
            'infer',
            lambda self: pytest.fail('unexpected dependency inference'),
        )
        notebook_factory.add_code(
            '# /// script\n# dependencies = []\n# ///\n__requires__ = ["matplotlib"]\n'
        )
        notebook_factory.add_code('import cowsay')
        notebook_factory.write()
        assert scripts.DepsReader.try_read(notebook_factory.path) == []


def _minimal_wheel(path, name):
    """
    Write a minimal, pure-Python wheel for a package called ``name``
    to the directory ``path`` and return the filename.
    """
    dist_info = f'{name}-1.dist-info'
    files = {
        f'{name}/__init__.py': '',
        f'{dist_info}/METADATA': f'Metadata-Version: 2.1\nName: {name}\nVersion: 1\n',
        f'{dist_info}/WHEEL': (
            'Wheel-Version: 1.0\nGenerator: pip-run-tests\n'
            'Root-Is-Purelib: true\nTag: py3-none-any\n'
        ),
    }

    def record_line(arcname, content):
        digest = hashlib.sha256(content.encode()).digest()
        b64 = base64.urlsafe_b64encode(digest).rstrip(b'=').decode()
        return f'{arcname},sha256={b64},{len(content.encode())}\n'

    record = ''.join(itertools.starmap(record_line, files.items()))
    files[f'{dist_info}/RECORD'] = record + f'{dist_info}/RECORD,,\n'
    filename = f'{name}-1-py3-none-any.whl'
    with zipfile.ZipFile(path / filename, 'w') as whl:
        for arcname, content in files.items():
            whl.writestr(arcname, content)
    return filename


def test_pkg_loaded_from_alternate_index(tmp_path):
    """
    Create a script that loads a package from an alternate
    (local, PEP 503) index and ensure it runs.
    """
    index = tmp_path / 'index'
    project = index / 'barbazquux'
    project.mkdir(parents=True)
    filename = _minimal_wheel(index, 'barbazquux')
    project.joinpath('index.html').write_text(
        f'<a href="../{filename}">{filename}</a>\n', encoding='utf-8'
    )
    index_url = index.as_uri() + '/'
    jaraco.path.build(
        {
            'script': DALS(
                f"""
                __requires__ = ['barbazquux']
                __index_url__ = {index_url!r}
                import barbazquux
                print("Import succeeded")
                """
            )
        },
        tmp_path,
    )
    cmd = [sys.executable, '-m', 'pip-run', '-v', '--', str(tmp_path / 'script')]

    out = subprocess.check_output(cmd, text=True, encoding='utf-8')
    assert 'Import succeeded' in out
    if deps.installer(None)[0] == 'pip':  # pragma: no cover
        # uv won't emit the index
        assert index_url in out


def _minimal_flit(name):
    return {
        'pyproject.toml': DALS(
            f"""
            [project]
            name = "{name}"
            # flit requires a version
            version = "1"
            # flit requires a description
            description = ""

            [build-system]
            build-backend = "flit_core.buildapi"
            requires = ["flit_core"]
            """
        ),
        name: {
            # flit requires an init file
            '__init__.py': '',
        },
    }


def test_pkg_loaded_from_url(tmp_path):
    """
    Create a script whose dependency is only installable
    from a custom url and ensure it runs.
    """
    dependency = tmp_path / 'barbazquux-1.0'
    url_req = f'barbazquux @ {dependency.as_uri()}'
    jaraco.path.build(
        {
            'barbazquux-1.0': _minimal_flit('barbazquux'),
            'script_dir': {
                'script': DALS(
                    f"""
                    __requires__ = [{url_req!r}]
                    import barbazquux
                    print("Successfully imported barbazquux")
                    """
                ),
            },
        },
        tmp_path,
    )

    script = tmp_path.joinpath('script_dir', 'script')
    cmd = [
        sys.executable,
        '-m',
        'pip-run',
        '--no-index',
        '--no-build-isolation',
        '--',
        str(script),
    ]
    out = subprocess.check_output(cmd, text=True, encoding='utf-8')
    assert 'Successfully imported barbazquux' in out
