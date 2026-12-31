# Clone pairs to label (blind, one owner)

Write `clone`, `not` or `unsure` after each verdict line. clone = at least 70% of the
longer body's statements correspond one to one (names, literals or small edits may
differ), so a fix to one would likely be needed in the other.

## 36588928
verdict:

`flask/src/flask/ctx.py:528`

```python
def __getattr__(name: str) -> t.Any:
    import warnings
    if name == 'RequestContext':
        warnings.warn("'RequestContext' has merged with 'AppContext', and will be removed in Flask 4.0. Use 'AppContext' instead.", DeprecationWarning, stacklevel=2)
        return AppContext
    raise AttributeError(name)
```

`flask/src/flask/globals.py:65`

```python
def __getattr__(name: str) -> t.Any:
    import warnings
    if name == 'request_ctx':
        warnings.warn("'request_ctx' has merged with 'app_ctx', and will be removed in Flask 4.0. Use 'app_ctx' instead.", DeprecationWarning, stacklevel=2)
        return app_ctx
    raise AttributeError(name)
```

## 583a2bf6
verdict:

`requests/tests/test_utils.py:924`

```python
def test_should_bypass_proxies_win_registry_bad_values(monkeypatch):
    import winreg

    class RegHandle:

        def Close(self):
            pass
    ie_settings = RegHandle()

    def OpenKey(key, subkey):
        return ie_settings

    def QueryValueEx(key, value_name):
        if key is ie_settings:
            if value_name == 'ProxyEnable':
                return ['']
            elif value_name == 'ProxyOverride':
                return ['192.168.*;127.0.0.1;localhost.localdomain;172.16.1.1']
    monkeypatch.setenv('http_proxy', '')
    monkeypatch.setenv('https_proxy', '')
    monkeypatch.setenv('no_proxy', '')
    monkeypatch.setenv('NO_PROXY', '')
    monkeypatch.setattr(winreg, 'OpenKey', OpenKey)
    monkeypatch.setattr(winreg, 'QueryValueEx', QueryValueEx)
    assert should_bypass_proxies('http://172.16.1.1/', None) is False
```

`requests/tests/test_utils.py:985`

```python
def test_should_bypass_proxies_win_registry_ProxyOverride_value(monkeypatch):
    import winreg

    class RegHandle:

        def Close(self):
            pass
    ie_settings = RegHandle()

    def OpenKey(key, subkey):
        return ie_settings

    def QueryValueEx(key, value_name):
        if key is ie_settings:
            if value_name == 'ProxyEnable':
                return [1]
            elif value_name == 'ProxyOverride':
                return ['192.168.*;127.0.0.1;localhost.localdomain;172.16.1.1;<-loopback>;']
    monkeypatch.setenv('NO_PROXY', '')
    monkeypatch.setenv('no_proxy', '')
    monkeypatch.setattr(winreg, 'OpenKey', OpenKey)
    monkeypatch.setattr(winreg, 'QueryValueEx', QueryValueEx)
    assert should_bypass_proxies('http://example.com/', None) is False
```

## 5bc626ab
verdict:

`requests/src/requests/api.py:117`

```python
def post(url: _t.UriType, data: _t.DataType=None, json: _t.JsonType=None, **kwargs: Unpack[_t.PostKwargs]) -> Response:
    return request('post', url, data=data, json=json, **kwargs)
```

`requests/src/requests/api.py:154`

```python
def patch(url: _t.UriType, data: _t.DataType=None, **kwargs: Unpack[_t.DataKwargs]) -> Response:
    return request('patch', url, data=data, **kwargs)
```

## 7bb703fd
verdict:

`flask/tests/test_blueprints.py:459`

```python
def test_add_template_filter_with_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    def super_reverse(s):
        return s[::-1]
    bp.add_app_template_filter(super_reverse)
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

`flask/tests/test_templating.py:227`

```python
def test_add_template_filter_with_name_and_template(app, client):

    def my_reverse(s):
        return s[::-1]
    app.add_template_filter(my_reverse, 'super_reverse')

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

## d0802aad
verdict:

`flask/tests/test_blueprints.py:653`

```python
def test_add_template_test_with_name_and_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    def is_boolean(value):
        return isinstance(value, bool)
    bp.add_app_template_test(is_boolean, 'boolean')
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

`flask/tests/test_templating.py:318`

```python
def test_add_template_test_with_template(app, client):

    def boolean(value):
        return isinstance(value, bool)
    app.add_template_test(boolean)

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

## 4adcaecc
verdict:

`click/tests/test_types/test_FloatRange.py:27`

```python
def test_range_fail(type, value, expect):
    with pytest.raises(click.BadParameter) as exc_info:
        type.convert(value, None, None)
    assert expect in exc_info.value.message
```

`click/tests/test_types/test_IntRange.py:34`

```python
def test_range_fail(type, value, expect):
    with pytest.raises(click.BadParameter) as exc_info:
        type.convert(value, None, None)
    assert expect in exc_info.value.message
```

## 7130a844
verdict:

`flask/tests/test_blueprints.py:547`

```python
def test_add_template_test(app):
    bp = flask.Blueprint('bp', __name__)

    def is_boolean(value):
        return isinstance(value, bool)
    bp.add_app_template_test(is_boolean)
    app.register_blueprint(bp, url_prefix='/py')
    assert 'is_boolean' in app.jinja_env.tests.keys()
    assert app.jinja_env.tests['is_boolean'] == is_boolean
    assert app.jinja_env.tests['is_boolean'](False)
```

`flask/tests/test_blueprints.py:573`

```python
def test_add_template_test_with_name(app):
    bp = flask.Blueprint('bp', __name__)

    def is_boolean(value):
        return isinstance(value, bool)
    bp.add_app_template_test(is_boolean, 'boolean')
    app.register_blueprint(bp, url_prefix='/py')
    assert 'boolean' in app.jinja_env.tests.keys()
    assert app.jinja_env.tests['boolean'] == is_boolean
    assert app.jinja_env.tests['boolean'](False)
```

## 64fc7ba9
verdict:

`click/tests/test_formatting.py:222`

```python
def test_formatting_usage_error_no_help(runner):

    @click.command(add_help_option=False)
    @click.argument('arg')
    def cmd(arg):
        click.echo(f'arg:{arg}')
    result = runner.invoke(cmd, [])
    assert result.exit_code == 2
    assert result.output.splitlines() == ['Usage: cmd [OPTIONS] ARG', '', "Error: Missing argument 'ARG'."]
```

`click/tests/test_formatting.py:237`

```python
def test_formatting_usage_custom_help(runner):

    @click.command(context_settings=dict(help_option_names=['--man']))
    @click.argument('arg')
    def cmd(arg):
        click.echo(f'arg:{arg}')
    result = runner.invoke(cmd, [])
    assert result.exit_code == 2
    assert result.output.splitlines() == ['Usage: cmd [OPTIONS] ARG', "Try 'cmd --man' for help.", '', "Error: Missing argument 'ARG'."]
```

## 4f12d050
verdict:

`click/tests/test_arguments.py:898`

```python
def test_deprecated_empty_help_no_leading_space(help_text, deprecated, expected):
    arg = click.Argument(['foo'], required=False, help=help_text, deprecated=deprecated)
    ctx = click.Context(click.Command('cli'))
    assert arg.get_help_record(ctx)[1] == expected
```

`click/tests/test_options.py:66`

```python
def test_deprecated_empty_help_no_leading_space(help_text, deprecated, expected):
    opt = click.Option(['--foo'], help=help_text, deprecated=deprecated)
    ctx = click.Context(click.Command('cli'))
    assert opt.get_help_record(ctx)[1] == expected
```

## 003347cc
verdict:

`requests/tests/test_requests.py:2039`

```python
def test_rewind_body_no_seek(self):

    class BadFileObj:

        def __init__(self, data):
            self.data = data

        def tell(self):
            return 0

        def __iter__(self):
            return
    data = BadFileObj('the data')
    prep = requests.Request('GET', 'http://example.com', data=data).prepare()
    assert prep._body_position == 0
    with pytest.raises(UnrewindableBodyError) as e:
        requests.utils.rewind_body(prep)
    assert 'Unable to rewind request body' in str(e)
```

`requests/tests/test_requests.py:2059`

```python
def test_rewind_body_failed_seek(self):

    class BadFileObj:

        def __init__(self, data):
            self.data = data

        def tell(self):
            return 0

        def seek(self, pos, whence=0):
            raise OSError()

        def __iter__(self):
            return
    data = BadFileObj('the data')
    prep = requests.Request('GET', 'http://example.com', data=data).prepare()
    assert prep._body_position == 0
    with pytest.raises(UnrewindableBodyError) as e:
        requests.utils.rewind_body(prep)
    assert 'error occurred when rewinding request body' in str(e)
```

## 7e686fda
verdict:

`flask/src/flask/sansio/blueprints.py:624`

```python
def after_app_request(self, f: T_after_request) -> T_after_request:
    self.record_once(lambda s: s.app.after_request_funcs.setdefault(None, []).append(f))
    return f
```

`flask/src/flask/sansio/blueprints.py:634`

```python
def teardown_app_request(self, f: T_teardown) -> T_teardown:
    self.record_once(lambda s: s.app.teardown_request_funcs.setdefault(None, []).append(f))
    return f
```

## 1b1aa73b
verdict:

`click/tests/test_shell_completion.py:213`

```python
def test_option_flag():
    cli = Command('cli', add_help_option=False, params=[Option(['--on/--off']), Argument(['a'], type=Choice(['a1', 'a2', 'b']))])
    assert _get_words(cli, [], '--') == ['--on', '--off']
    assert _get_words(cli, ['--on'], 'a') == ['a1', 'a2']
```

`click/tests/test_shell_completion.py:293`

```python
def test_double_dash():
    cli = Command('cli', add_help_option=False, params=[Option(['--opt']), Argument(['name'], type=Choice(['name', '--', '-o', '--opt']))])
    assert _get_words(cli, [], '-') == ['--opt']
    assert _get_words(cli, ['value'], '-') == ['--opt']
    assert _get_words(cli, [], '') == ['name', '--', '-o', '--opt']
    assert _get_words(cli, ['--'], '') == ['name', '--', '-o', '--opt']
```

## f779eff2
verdict:

`flask/tests/test_blueprints.py:426`

```python
def test_template_filter_with_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    @bp.app_template_filter()
    def super_reverse(s):
        return s[::-1]
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

`flask/tests/test_templating.py:187`

```python
def test_template_filter_with_template(app, client):

    @app.template_filter()
    def super_reverse(s):
        return s[::-1]

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

## a82b3f7d
verdict:

`flask/src/flask/app.py:390`

```python
def send_static_file(self, filename: str) -> Response:
    if not self.has_static_folder:
        raise RuntimeError("'static_folder' must be set to serve static_files.")
    max_age = self.get_send_file_max_age(filename)
    return send_from_directory(t.cast(str, self.static_folder), filename, max_age=max_age)
```

`flask/src/flask/blueprints.py:82`

```python
def send_static_file(self, filename: str) -> Response:
    if not self.has_static_folder:
        raise RuntimeError("'static_folder' must be set to serve static_files.")
    max_age = self.get_send_file_max_age(filename)
    return send_from_directory(t.cast(str, self.static_folder), filename, max_age=max_age)
```

## 318715d5
verdict:

`flask/tests/test_blueprints.py:459`

```python
def test_add_template_filter_with_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    def super_reverse(s):
        return s[::-1]
    bp.add_app_template_filter(super_reverse)
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

`flask/tests/test_templating.py:214`

```python
def test_template_filter_with_name_and_template(app, client):

    @app.template_filter('super_reverse')
    def my_reverse(s):
        return s[::-1]

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

## a9f95ed6
verdict:

`flask/tests/test_cli.py:397`

```python
def test_no_command_echo_loading_error():
    from flask.cli import cli
    try:
        runner = CliRunner(mix_stderr=False)
    except (DeprecationWarning, TypeError):
        runner = CliRunner()
    result = runner.invoke(cli, ['missing'])
    assert result.exit_code == 2
    assert 'FLASK_APP' in result.stderr
    assert 'Usage:' in result.stderr
```

`flask/tests/test_cli.py:412`

```python
def test_help_echo_loading_error():
    from flask.cli import cli
    try:
        runner = CliRunner(mix_stderr=False)
    except (DeprecationWarning, TypeError):
        runner = CliRunner()
    result = runner.invoke(cli, ['--help'])
    assert result.exit_code == 0
    assert 'FLASK_APP' in result.stderr
    assert 'Usage:' in result.stdout
```

## a5ce19fc
verdict:

`click/tests/test_formatting.py:57`

```python
def test_wrapping_long_options_strings(runner):

    @click.group()
    def cli():
        """Top level command"""

    @cli.group()
    def a_very_long():
        """Second level"""

    @a_very_long.command()
    @click.argument('first')
    @click.argument('second')
    @click.argument('third')
    @click.argument('fourth')
    @click.argument('fifth')
    @click.argument('sixth')
    def command():
        """A command."""
    result = runner.invoke(cli, ['a-very-long', 'command', '--help'], terminal_width=54)
    assert not result.exception
    assert result.output.splitlines() == ['Usage: cli a-very-long command [OPTIONS] FIRST SECOND', '                               THIRD FOURTH FIFTH', '                               SIXTH', '', '  A command.', '', 'Options:', '  --help  Show this message and exit.']
```

`click/tests/test_formatting.py:92`

```python
def test_wrapping_long_command_name(runner):

    @click.group()
    def cli():
        """Top level command"""

    @cli.group()
    def a_very_very_very_long():
        """Second level"""

    @a_very_very_very_long.command()
    @click.argument('first')
    @click.argument('second')
    @click.argument('third')
    @click.argument('fourth')
    @click.argument('fifth')
    @click.argument('sixth')
    def command():
        """A command."""
    result = runner.invoke(cli, ['a-very-very-very-long', 'command', '--help'], terminal_width=54)
    assert not result.exception
    assert result.output.splitlines() == ['Usage: cli a-very-very-very-long command ', '           [OPTIONS] FIRST SECOND THIRD FOURTH FIFTH', '           SIXTH', '', '  A command.', '', 'Options:', '  --help  Show this message and exit.']
```

## 462d3268
verdict:

`click/tests/test_stream_lifecycle.py:66`

```python
def test_wrapper_close_does_not_close_underlying_buffer():
    buf = io.BytesIO()
    wrapper = _NamedTextIOWrapper(buf, encoding='utf-8', name='t', mode='w')
    wrapper.write('hello')
    wrapper.flush()
    wrapper.close()
    assert not buf.closed
    assert buf.getvalue() == b'hello'
```

`click/tests/test_stream_lifecycle.py:89`

```python
def test_multiple_wrappers_same_buffer():
    buf = io.BytesIO()
    w1 = _NamedTextIOWrapper(buf, encoding='utf-8', name='a', mode='w')
    w2 = _NamedTextIOWrapper(buf, encoding='utf-8', name='b', mode='w')
    w1.write('one')
    w1.flush()
    w1.close()
    w2.write('two')
    w2.flush()
    w2.close()
    assert not buf.closed
    assert buf.getvalue() == b'onetwo'
```

## 022ef95e
verdict:

`click/tests/test_arguments.py:1205`

```python
def test_argument_custom_class_can_override_type_cast_value_and_never_sees_unset(runner, argument_kwargs, pass_argv):

    class CustomArgument(click.Argument):

        def type_cast_value(self, ctx, value):
            assert value is not UNSET
            return value

    @click.command()
    @click.argument('myarg', **argument_kwargs, cls=CustomArgument)
    def cmd(myarg):
        click.echo('ok')
    result = runner.invoke(cmd, pass_argv)
    assert not result.exception
    assert result.exit_code == 0
```

`click/tests/test_options.py:1317`

```python
def test_option_custom_class_can_override_type_cast_value_and_never_sees_unset(runner, param_decl, option_kwargs, pass_argv):

    class CustomOption(click.Option):

        def type_cast_value(self, ctx, value):
            assert value is not UNSET
            return value

    @click.command()
    @click.option('myparam', param_decl, **option_kwargs, cls=CustomOption)
    def cmd(myparam):
        click.echo('ok')
    result = runner.invoke(cmd, pass_argv)
    assert not result.exception
    assert result.exit_code == 0
```

## d84a125c
verdict:

`click/tests/test_basic.py:197`

```python
def test_string_option(runner, args, expect):

    @click.command()
    @click.option('--s', default='no value')
    def cli(s):
        click.echo(f'S:[{s}]')
    result = runner.invoke(cli, args)
    assert expect in result.output
    if expect.startswith('Error:'):
        assert result.exception is not None
    else:
        assert result.exception is None
```

`click/tests/test_basic.py:271`

```python
def test_float_option(runner, args, expect):

    @click.command()
    @click.option('--f', default=42.0)
    def cli(f):
        click.echo(f'F:[{f}]')
    result = runner.invoke(cli, args)
    assert expect in result.output
    if expect.startswith('Error:'):
        assert result.exception is not None
    else:
        assert result.exception is None
```

## 0f2d965e
verdict:

`flask/src/flask/sansio/app.py:671`

```python
def template_filter(self, name: T_template_filter | str | None=None) -> T_template_filter | t.Callable[[T_template_filter], T_template_filter]:
    if callable(name):
        self.add_template_filter(name)
        return name

    def decorator(f: T_template_filter) -> T_template_filter:
        self.add_template_filter(f, name=name)
        return f
    return decorator
```

`flask/src/flask/sansio/blueprints.py:450`

```python
def app_template_filter(self, name: T_template_filter | str | None=None) -> T_template_filter | t.Callable[[T_template_filter], T_template_filter]:
    if callable(name):
        self.add_app_template_filter(name)
        return name

    def decorator(f: T_template_filter) -> T_template_filter:
        self.add_app_template_filter(f, name=name)
        return f
    return decorator
```

## 5ed90c57
verdict:

`click/src/click/shell_completion.py:431`

```python
def get_completion_args(self) -> tuple[list[str], str]:
    cwords = split_arg_string(os.environ['COMP_WORDS'])
    cword = int(os.environ['COMP_CWORD'])
    args = cwords[1:cword]
    try:
        incomplete = cwords[cword]
    except IndexError:
        incomplete = ''
    return (args, incomplete)
```

`click/src/click/shell_completion.py:525`

```python
def get_completion_args(self) -> tuple[list[str], str]:
    cwords = split_arg_string(os.environ['COMP_WORDS'])
    cword = int(os.environ['COMP_CWORD'])
    args = cwords[1:cword]
    try:
        incomplete = cwords[cword]
    except IndexError:
        incomplete = ''
    return (args, incomplete)
```

## 649744fe
verdict:

`flask/tests/test_templating.py:24`

```python
def test_original_win(app, client):

    @app.route('/')
    def index():
        return flask.render_template_string('{{ config }}', config=42)
    rv = client.get('/')
    assert rv.data == b'42'
```

`flask/tests/test_templating.py:33`

```python
def test_simple_stream(app, client):

    @app.route('/')
    def index():
        return flask.stream_template_string('{{ config }}', config=42)
    rv = client.get('/')
    assert rv.data == b'42'
```

## 752239d9
verdict:

`click/tests/test_basic.py:536`

```python
def test_choice_argument(runner):

    @click.command()
    @click.argument('method', type=click.Choice(['foo', 'bar', 'baz']))
    def cli(method):
        click.echo(method)
    result = runner.invoke(cli, ['foo'])
    assert not result.exception
    assert result.output == 'foo\n'
    result = runner.invoke(cli, ['meh'])
    assert result.exit_code == 2
    assert "Invalid value for '{foo|bar|baz}': 'meh' is not one of 'foo', 'bar', 'baz'." in result.output
    result = runner.invoke(cli, ['--help'])
    assert '{foo|bar|baz}' in result.output
```

`click/tests/test_basic.py:584`

```python
def test_choice_argument_custom_type(runner):

    class MyClass:

        def __init__(self, value: str) -> None:
            self.value = value

        def __str__(self) -> str:
            return self.value

    @click.command()
    @click.argument('method', type=click.Choice([MyClass('foo'), MyClass('bar'), MyClass('baz')]))
    def cli(method: MyClass):
        assert isinstance(method, MyClass)
        click.echo(method)
    result = runner.invoke(cli, ['foo'])
    assert not result.exception
    assert result.output == 'foo\n'
    result = runner.invoke(cli, ['meh'])
    assert result.exit_code == 2
    assert "Invalid value for '{foo|bar|baz}': 'meh' is not one of 'foo', 'bar', 'baz'." in result.output
    result = runner.invoke(cli, ['--help'])
    assert '{foo|bar|baz}' in result.output
```

## a580e6eb
verdict:

`flask/src/flask/sansio/app.py:721`

```python
def template_test(self, name: T_template_test | str | None=None) -> T_template_test | t.Callable[[T_template_test], T_template_test]:
    if callable(name):
        self.add_template_test(name)
        return name

    def decorator(f: T_template_test) -> T_template_test:
        self.add_template_test(f, name=name)
        return f
    return decorator
```

`flask/src/flask/sansio/blueprints.py:562`

```python
def app_template_global(self, name: T_template_global | str | None=None) -> T_template_global | t.Callable[[T_template_global], T_template_global]:
    if callable(name):
        self.add_app_template_global(name)
        return name

    def decorator(f: T_template_global) -> T_template_global:
        self.add_app_template_global(f, name=name)
        return f
    return decorator
```

## c05f842c
verdict:

`requests/tests/test_requests.py:2039`

```python
def test_rewind_body_no_seek(self):

    class BadFileObj:

        def __init__(self, data):
            self.data = data

        def tell(self):
            return 0

        def __iter__(self):
            return
    data = BadFileObj('the data')
    prep = requests.Request('GET', 'http://example.com', data=data).prepare()
    assert prep._body_position == 0
    with pytest.raises(UnrewindableBodyError) as e:
        requests.utils.rewind_body(prep)
    assert 'Unable to rewind request body' in str(e)
```

`requests/tests/test_requests.py:2082`

```python
def test_rewind_body_failed_tell(self):

    class BadFileObj:

        def __init__(self, data):
            self.data = data

        def tell(self):
            raise OSError()

        def __iter__(self):
            return
    data = BadFileObj('the data')
    prep = requests.Request('GET', 'http://example.com', data=data).prepare()
    assert prep._body_position is not None
    with pytest.raises(UnrewindableBodyError) as e:
        requests.utils.rewind_body(prep)
    assert 'Unable to rewind request body' in str(e)
```

## 3c3c23ce
verdict:

`flask/tests/test_basic.py:1435`

```python
def test_static_url_path():
    app = flask.Flask(__name__, static_url_path='/foo')
    app.testing = True
    with app.test_client().get('/foo/index.html') as rv:
        assert rv.status_code == 200
    with app.test_request_context():
        assert flask.url_for('static', filename='index.html') == '/foo/index.html'
```

`flask/tests/test_basic.py:1446`

```python
def test_static_url_path_with_ending_slash():
    app = flask.Flask(__name__, static_url_path='/foo/')
    app.testing = True
    with app.test_client().get('/foo/index.html') as rv:
        assert rv.status_code == 200
    with app.test_request_context():
        assert flask.url_for('static', filename='index.html') == '/foo/index.html'
```

## 6924f9a4
verdict:

`flask/tests/test_blueprints.py:426`

```python
def test_template_filter_with_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    @bp.app_template_filter()
    def super_reverse(s):
        return s[::-1]
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

`flask/tests/test_templating.py:214`

```python
def test_template_filter_with_name_and_template(app, client):

    @app.template_filter('super_reverse')
    def my_reverse(s):
        return s[::-1]

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

## 342ff9cc
verdict:

`click/tests/test_shell_completion.py:516`

```python
def test_add_completion_class():
    assert 'mysh' not in click.shell_completion._available_shells

    class MyshComplete(ShellComplete):
        name = 'mysh'
        source_template = 'dummy source'
    assert 'mysh' not in click.shell_completion._available_shells
    assert add_completion_class(MyshComplete) is MyshComplete
    assert 'mysh' in click.shell_completion._available_shells
    assert click.shell_completion._available_shells['mysh'] is MyshComplete
```

`click/tests/test_shell_completion.py:562`

```python
def test_add_completion_class_decorator():
    assert 'mysh' not in click.shell_completion._available_shells

    @add_completion_class
    class MyshComplete(ShellComplete):
        name = 'mysh'
        source_template = 'dummy source'
    assert 'mysh' in click.shell_completion._available_shells
    assert click.shell_completion._available_shells['mysh'] is MyshComplete
```

## 4110028c
verdict:

`flask/tests/test_blueprints.py:636`

```python
def test_template_test_with_name_and_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    @bp.app_template_test('boolean')
    def is_boolean(value):
        return isinstance(value, bool)
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

`flask/tests/test_blueprints.py:653`

```python
def test_add_template_test_with_name_and_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    def is_boolean(value):
        return isinstance(value, bool)
    bp.add_app_template_test(is_boolean, 'boolean')
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

## 64d47625
verdict:

`flask/src/flask/sansio/blueprints.py:624`

```python
def after_app_request(self, f: T_after_request) -> T_after_request:
    self.record_once(lambda s: s.app.after_request_funcs.setdefault(None, []).append(f))
    return f
```

`flask/src/flask/sansio/blueprints.py:673`

```python
def app_url_value_preprocessor(self, f: T_url_value_preprocessor) -> T_url_value_preprocessor:
    self.record_once(lambda s: s.app.url_value_preprocessors.setdefault(None, []).append(f))
    return f
```

## 5f08d5ae
verdict:

`flask/tests/test_helpers.py:229`

```python
def test_streaming_with_context(self, app, client):

    @app.route('/')
    def index():

        def generate():
            yield 'Hello '
            yield flask.request.args['name']
            yield '!'
        return flask.Response(flask.stream_with_context(generate()))
    rv = client.get('/?name=World')
    assert rv.data == b'Hello World!'
```

`flask/tests/test_helpers.py:275`

```python
def index():

    def generate():
        yield 'Hello '
        yield flask.request.args['name']
        yield '!'
    return flask.Response(flask.stream_with_context(Wrapper(generate())))
```

## 0cddd5e3
verdict:

`requests/tests/test_requests.py:277`

```python
def test_http_301_changes_post_to_get(self, httpbin):
    r = requests.post(httpbin('status', '301'))
    assert r.status_code == 200
    assert r.request.method == 'GET'
    assert r.history[0].status_code == 301
    assert r.history[0].is_redirect
```

`requests/tests/test_requests.py:292`

```python
def test_http_302_changes_post_to_get(self, httpbin):
    r = requests.post(httpbin('status', '302'))
    assert r.status_code == 200
    assert r.request.method == 'GET'
    assert r.history[0].status_code == 302
    assert r.history[0].is_redirect
```

## a6e39f76
verdict:

`requests/tests/test_requests.py:292`

```python
def test_http_302_changes_post_to_get(self, httpbin):
    r = requests.post(httpbin('status', '302'))
    assert r.status_code == 200
    assert r.request.method == 'GET'
    assert r.history[0].status_code == 302
    assert r.history[0].is_redirect
```

`requests/tests/test_requests.py:306`

```python
def test_http_303_changes_post_to_get(self, httpbin):
    r = requests.post(httpbin('status', '303'))
    assert r.status_code == 200
    assert r.request.method == 'GET'
    assert r.history[0].status_code == 303
    assert r.history[0].is_redirect
```

## 260bf4cf
verdict:

`flask/tests/test_views.py:17`

```python
def test_basic_view(app):

    class Index(flask.views.View):
        methods = ['GET', 'POST']

        def dispatch_request(self):
            return flask.request.method
    app.add_url_rule('/', view_func=Index.as_view('index'))
    common_test(app)
```

`flask/tests/test_views.py:182`

```python
def test_endpoint_override(app):
    app.debug = True

    class Index(flask.views.View):
        methods = ['GET', 'POST']

        def dispatch_request(self):
            return flask.request.method
    app.add_url_rule('/', view_func=Index.as_view('index'))
    with pytest.raises(AssertionError):
        app.add_url_rule('/other', view_func=Index.as_view('index'))
    common_test(app)
```

## 3c63b756
verdict:

`flask/src/flask/sansio/blueprints.py:614`

```python
def before_app_request(self, f: T_before_request) -> T_before_request:
    self.record_once(lambda s: s.app.before_request_funcs.setdefault(None, []).append(f))
    return f
```

`flask/src/flask/sansio/blueprints.py:644`

```python
def app_context_processor(self, f: T_template_context_processor) -> T_template_context_processor:
    self.record_once(lambda s: s.app.template_context_processors.setdefault(None, []).append(f))
    return f
```

## a3f4f2af
verdict:

`flask/tests/test_blueprints.py:413`

```python
def test_add_template_filter_with_name(app):
    bp = flask.Blueprint('bp', __name__)

    def my_reverse(s):
        return s[::-1]
    bp.add_app_template_filter(my_reverse, 'strrev')
    app.register_blueprint(bp, url_prefix='/py')
    assert 'strrev' in app.jinja_env.filters.keys()
    assert app.jinja_env.filters['strrev'] == my_reverse
    assert app.jinja_env.filters['strrev']('abcd') == 'dcba'
```

`flask/tests/test_templating.py:167`

```python
def test_template_filter_with_name(app):

    @app.template_filter('strrev')
    def my_reverse(s):
        return s[::-1]
    assert 'strrev' in app.jinja_env.filters.keys()
    assert app.jinja_env.filters['strrev'] == my_reverse
    assert app.jinja_env.filters['strrev']('abcd') == 'dcba'
```

## bc9de768
verdict:

`click/tests/test_options.py:1202`

```python
def test_case_insensitive_choice(runner):

    @click.command()
    @click.option('--foo', type=click.Choice(['Orange', 'Apple'], case_sensitive=False))
    def cmd(foo):
        click.echo(foo)
    result = runner.invoke(cmd, ['--foo', 'apple'])
    assert result.exit_code == 0
    assert result.output == 'Apple\n'
    result = runner.invoke(cmd, ['--foo', 'oRANGe'])
    assert result.exit_code == 0
    assert result.output == 'Orange\n'
    result = runner.invoke(cmd, ['--foo', 'Apple'])
    assert result.exit_code == 0
    assert result.output == 'Apple\n'

    @click.command()
    @click.option('--foo', type=click.Choice(['Orange', 'Apple']))
    def cmd2(foo):
        click.echo(foo)
    result = runner.invoke(cmd2, ['--foo', 'apple'])
    assert result.exit_code == 2
    result = runner.invoke(cmd2, ['--foo', 'oRANGe'])
    assert result.exit_code == 2
    result = runner.invoke(cmd2, ['--foo', 'Apple'])
    assert result.exit_code == 0
```

`click/tests/test_options.py:1235`

```python
def test_case_insensitive_choice_returned_exactly(runner):

    @click.command()
    @click.option('--foo', type=click.Choice(['Orange', 'Apple'], case_sensitive=False))
    def cmd(foo):
        click.echo(foo)
    result = runner.invoke(cmd, ['--foo', 'apple'])
    assert result.exit_code == 0
    assert result.output == 'Apple\n'
```

## 61c023b2
verdict:

`flask/tests/test_blueprints.py:493`

```python
def test_add_template_filter_with_name_and_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    def my_reverse(s):
        return s[::-1]
    bp.add_app_template_filter(my_reverse, 'super_reverse')
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

`flask/tests/test_templating.py:214`

```python
def test_template_filter_with_name_and_template(app, client):

    @app.template_filter('super_reverse')
    def my_reverse(s):
        return s[::-1]

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

## f7359cca
verdict:

`click/examples/imagepipe/imagepipe.py:165`

```python
def convert_rotation(ctx, param, value):
    if value is None:
        return
    value = value.lower()
    if value in ('90', 'r', 'right'):
        return (Image.ROTATE_90, 90)
    if value in ('180', '-180'):
        return (Image.ROTATE_180, 180)
    if value in ('-90', '270', 'l', 'left'):
        return (Image.ROTATE_270, 270)
    raise click.BadParameter(f"invalid rotation '{value}'")
```

`click/examples/imagepipe/imagepipe.py:178`

```python
def convert_flip(ctx, param, value):
    if value is None:
        return
    value = value.lower()
    if value in ('lr', 'leftright'):
        return (Image.FLIP_LEFT_RIGHT, 'left to right')
    if value in ('tb', 'topbottom', 'upsidedown', 'ud'):
        return (Image.FLIP_LEFT_RIGHT, 'top to bottom')
    raise click.BadParameter(f"invalid flip '{value}'")
```

## e0b46a80
verdict:

`click/tests/test_arguments.py:908`

```python
def test_deprecated_warning(runner, deprecated):

    @click.command()
    @click.argument('my-argument', required=False, deprecated=deprecated, default='default argument')
    def cli(my_argument: str):
        click.echo(f'{my_argument}')
    result = runner.invoke(cli, [])
    assert result.exit_code == 0, result.output
    assert 'is deprecated' not in result.output
    result = runner.invoke(cli, ['hello'])
    assert result.exit_code == 0, result.output
    assert "argument 'MY_ARGUMENT' is deprecated" in result.output
    if isinstance(deprecated, str):
        assert deprecated in result.output
```

`click/tests/test_options.py:128`

```python
def test_deprecated_warning(runner, deprecated):

    @click.command()
    @click.option('--my-option', required=False, deprecated=deprecated, default='default option')
    def cli(my_option: str):
        click.echo(f'{my_option}')
    result = runner.invoke(cli, [])
    assert result.exit_code == 0, result.output
    assert 'is deprecated' not in result.output
    result = runner.invoke(cli, ['--my-option', 'hello'])
    assert result.exit_code == 0, result.output
    assert "option '--my-option' is deprecated" in result.output
    if isinstance(deprecated, str):
        assert deprecated in result.output
```

## 76c5ca60
verdict:

`click/tests/test_formatting.py:150`

```python
def test_formatting_usage_error(runner):

    @click.command()
    @click.argument('arg')
    def cmd(arg):
        click.echo(f'arg:{arg}')
    result = runner.invoke(cmd, [])
    assert result.exit_code == 2
    assert result.output.splitlines() == ['Usage: cmd [OPTIONS] ARG', "Try 'cmd --help' for help.", '', "Error: Missing argument 'ARG'."]
```

`click/tests/test_formatting.py:222`

```python
def test_formatting_usage_error_no_help(runner):

    @click.command(add_help_option=False)
    @click.argument('arg')
    def cmd(arg):
        click.echo(f'arg:{arg}')
    result = runner.invoke(cmd, [])
    assert result.exit_code == 2
    assert result.output.splitlines() == ['Usage: cmd [OPTIONS] ARG', '', "Error: Missing argument 'ARG'."]
```

## a27f5d61
verdict:

`flask/tests/test_basic.py:778`

```python
def test_teardown_request_handler(app, client):
    called = []

    @app.teardown_request
    def teardown_request(exc):
        called.append(True)
        return 'Ignored'

    @app.route('/')
    def root():
        return 'Response'
    rv = client.get('/')
    assert rv.status_code == 200
    assert b'Response' in rv.data
    assert len(called) == 1
```

`flask/tests/test_basic.py:796`

```python
def test_teardown_request_handler_debug_mode(app, client):
    called = []

    @app.teardown_request
    def teardown_request(exc):
        called.append(True)
        return 'Ignored'

    @app.route('/')
    def root():
        return 'Response'
    rv = client.get('/')
    assert rv.status_code == 200
    assert b'Response' in rv.data
    assert len(called) == 1
```

## f094677d
verdict:

`click/src/click/shell_completion.py:431`

```python
def get_completion_args(self) -> tuple[list[str], str]:
    cwords = split_arg_string(os.environ['COMP_WORDS'])
    cword = int(os.environ['COMP_CWORD'])
    args = cwords[1:cword]
    try:
        incomplete = cwords[cword]
    except IndexError:
        incomplete = ''
    return (args, incomplete)
```

`click/src/click/shell_completion.py:453`

```python
def get_completion_args(self) -> tuple[list[str], str]:
    cwords = split_arg_string(os.environ['COMP_WORDS'])
    cword = int(os.environ['COMP_CWORD'])
    args = cwords[1:cword]
    try:
        incomplete = cwords[cword]
    except IndexError:
        incomplete = ''
    return (args, incomplete)
```

## cf5da85e
verdict:

`flask/tests/test_templating.py:305`

```python
def test_template_test_with_template(app, client):

    @app.template_test()
    def boolean(value):
        return isinstance(value, bool)

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

`flask/tests/test_templating.py:332`

```python
def test_template_test_with_name_and_template(app, client):

    @app.template_test('boolean')
    def is_boolean(value):
        return isinstance(value, bool)

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

## 2693213d
verdict:

`flask/tests/test_blueprints.py:400`

```python
def test_template_filter_with_name(app):
    bp = flask.Blueprint('bp', __name__)

    @bp.app_template_filter('strrev')
    def my_reverse(s):
        return s[::-1]
    app.register_blueprint(bp, url_prefix='/py')
    assert 'strrev' in app.jinja_env.filters.keys()
    assert app.jinja_env.filters['strrev'] == my_reverse
    assert app.jinja_env.filters['strrev']('abcd') == 'dcba'
```

`flask/tests/test_templating.py:177`

```python
def test_add_template_filter_with_name(app):

    def my_reverse(s):
        return s[::-1]
    app.add_template_filter(my_reverse, 'strrev')
    assert 'strrev' in app.jinja_env.filters.keys()
    assert app.jinja_env.filters['strrev'] == my_reverse
    assert app.jinja_env.filters['strrev']('abcd') == 'dcba'
```

## 5680b64a
verdict:

`click/src/click/termui.py:139`

```python
def prompt(text: str, default: str | None=None, hide_input: bool=False, confirmation_prompt: bool | str=False, type: None=None, value_proc: None=None, prompt_suffix: str=': ', show_default: bool | str=True, err: bool=False, show_choices: bool=True) -> str:
    ...
```

`click/src/click/termui.py:154`

```python
def prompt(text: str, default: V | str | None=None, hide_input: bool=False, confirmation_prompt: bool | str=False, type: ParamType[V, str] | type[V] | None=None, value_proc: t.Callable[[str], V] | None=None, prompt_suffix: str=': ', show_default: bool | str=True, err: bool=False, show_choices: bool=True) -> V:
    ...
```

## 88c1ed9e
verdict:

`click/tests/test_testing.py:16`

```python
def test_runner():

    @click.command()
    def test():
        i = _get_binary_stream('stdin')
        o = _get_binary_stream('stdout')
        while True:
            chunk = i.read(4096)
            if not chunk:
                break
            o.write(chunk)
            o.flush()
    runner = CliRunner()
    result = runner.invoke(test, input='Hello World!\n')
    assert not result.exception
    assert result.output == 'Hello World!\n'
```

`click/tests/test_testing.py:34`

```python
def test_echo_stdin_stream():

    @click.command()
    def test():
        i = _get_binary_stream('stdin')
        o = _get_binary_stream('stdout')
        while True:
            chunk = i.read(4096)
            if not chunk:
                break
            o.write(chunk)
            o.flush()
    runner = CliRunner(echo_stdin=True)
    result = runner.invoke(test, input='Hello World!\n')
    assert not result.exception
    assert result.output == 'Hello World!\nHello World!\n'
```

## 2cd71975
verdict:

`flask/tests/test_basic.py:1803`

```python
def test_subdomain_matching():
    app = flask.Flask(__name__, subdomain_matching=True)
    client = app.test_client()
    app.config['SERVER_NAME'] = 'localhost.localdomain'

    @app.route('/', subdomain='<user>')
    def index(user):
        return f'index for {user}'
    rv = client.get('/', 'http://mitsuhiko.localhost.localdomain/')
    assert rv.data == b'index for mitsuhiko'
```

`flask/tests/test_basic.py:1816`

```python
def test_subdomain_matching_with_ports():
    app = flask.Flask(__name__, subdomain_matching=True)
    app.config['SERVER_NAME'] = 'localhost.localdomain:3000'
    client = app.test_client()

    @app.route('/', subdomain='<user>')
    def index(user):
        return f'index for {user}'
    rv = client.get('/', 'http://mitsuhiko.localhost.localdomain:3000/')
    assert rv.data == b'index for mitsuhiko'
```

## 84bdc8ae
verdict:

`flask/tests/test_blueprints.py:400`

```python
def test_template_filter_with_name(app):
    bp = flask.Blueprint('bp', __name__)

    @bp.app_template_filter('strrev')
    def my_reverse(s):
        return s[::-1]
    app.register_blueprint(bp, url_prefix='/py')
    assert 'strrev' in app.jinja_env.filters.keys()
    assert app.jinja_env.filters['strrev'] == my_reverse
    assert app.jinja_env.filters['strrev']('abcd') == 'dcba'
```

`flask/tests/test_templating.py:167`

```python
def test_template_filter_with_name(app):

    @app.template_filter('strrev')
    def my_reverse(s):
        return s[::-1]
    assert 'strrev' in app.jinja_env.filters.keys()
    assert app.jinja_env.filters['strrev'] == my_reverse
    assert app.jinja_env.filters['strrev']('abcd') == 'dcba'
```

## 95fcae7b
verdict:

`flask/tests/test_basic.py:120`

```python
def test_provide_automatic_options_method_disable(app: flask.Flask, client: FlaskClient) -> None:

    @app.route('/', methods=['OPTIONS'])
    def index():
        return ('', {'X-Test': 'test'})
    rv = client.options()
    assert rv.headers['X-Test'] == 'test'
```

`flask/tests/test_views.py:136`

```python
def test_provide_automatic_options_method_disable(app: flask.Flask, client: FlaskClient) -> None:

    class Index(flask.views.View):
        methods = ['OPTIONS']

        def dispatch_request(self):
            return ('', {'X-Test': 'test'})
    app.add_url_rule('/', view_func=Index.as_view('index'))
    rv = client.options()
    assert rv.headers['X-Test'] == 'test'
```

## 54205747
verdict:

`flask/tests/test_blueprints.py:586`

```python
def test_template_test_with_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    @bp.app_template_test()
    def boolean(value):
        return isinstance(value, bool)
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

`flask/tests/test_templating.py:305`

```python
def test_template_test_with_template(app, client):

    @app.template_test()
    def boolean(value):
        return isinstance(value, bool)

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

## 8f971cca
verdict:

`click/tests/test_context.py:536`

```python
def test_with_resource_exception() -> None:

    class TestContext(AbstractContextManager[list[int]]):
        _handle_exception: bool
        _base_val: int
        val: list[int]

        def __init__(self, base_val: int=1, *, handle_exception: bool=True) -> None:
            self._handle_exception = handle_exception
            self._base_val = base_val

        def __enter__(self) -> list[int]:
            self.val = [self._base_val]
            return self.val

        def __exit__(self, exc_type: type[BaseException] | None, exc_value: BaseException | None, traceback: TracebackType | None) -> bool | None:
            if not exc_type:
                self.val[0] = self._base_val - 1
                return None
            self.val[0] = self._base_val + 1
            return self._handle_exception

    class TestException(Exception):
        pass
    ctx = click.Context(click.Command('test'))
    base_val = 1
    with ctx.scope():
        rv = ctx.with_resource(TestContext(base_val=base_val))
        assert rv[0] == base_val
    assert rv == [base_val - 1]
    with ctx.scope():
        rv = ctx.with_resource(TestContext(base_val=base_val))
        raise TestException()
    assert rv == [base_val + 1]
    with pytest.raises(TestException):
        with ctx.scope():
            rv = ctx.with_resource(TestContext(base_val=base_val, handle_exception=False))
            raise TestException()
```

`click/tests/test_context.py:590`

```python
def test_with_resource_nested_exception() -> None:

    class TestContext(AbstractContextManager[list[int]]):
        _handle_exception: bool
        _base_val: int
        val: list[int]

        def __init__(self, base_val: int=1, *, handle_exception: bool=True) -> None:
            self._handle_exception = handle_exception
            self._base_val = base_val

        def __enter__(self) -> list[int]:
            self.val = [self._base_val]
            return self.val

        def __exit__(self, exc_type: type[BaseException] | None, exc_value: BaseException | None, traceback: TracebackType | None) -> bool | None:
            if not exc_type:
                self.val[0] = self._base_val - 1
                return None
            self.val[0] = self._base_val + 1
            return self._handle_exception

    class TestException(Exception):
        pass
    ctx = click.Context(click.Command('test'))
    base_val = 1
    base_val_nested = 11
    with ctx.scope():
        rv = ctx.with_resource(TestContext(base_val=base_val))
        rv_nested = ctx.with_resource(TestContext(base_val=base_val_nested))
        assert rv[0] == base_val
        assert rv_nested[0] == base_val_nested
    assert rv == [base_val - 1]
    assert rv_nested == [base_val_nested - 1]
    with ctx.scope():
        rv = ctx.with_resource(TestContext(base_val=base_val))
        rv_nested = ctx.with_resource(TestContext(base_val=base_val_nested))
        raise TestException()
    assert rv_nested == [base_val_nested + 1]
    assert rv == [base_val - 1]
    with ctx.scope():
        rv = ctx.with_resource(TestContext(base_val=base_val))
        rv_nested = ctx.with_resource(TestContext(base_val=base_val_nested, handle_exception=False))
        raise TestException()
    assert rv_nested == [base_val_nested + 1]
    assert rv == [base_val + 1]
    with pytest.raises(TestException):
        rv = ctx.with_resource(TestContext(base_val=base_val, handle_exception=False))
        rv_nested = ctx.with_resource(TestContext(base_val=base_val_nested, handle_exception=False))
        raise TestException()
```

## 82b0962b
verdict:

`flask/tests/test_templating.py:318`

```python
def test_add_template_test_with_template(app, client):

    def boolean(value):
        return isinstance(value, bool)
    app.add_template_test(boolean)

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

`flask/tests/test_templating.py:332`

```python
def test_template_test_with_name_and_template(app, client):

    @app.template_test('boolean')
    def is_boolean(value):
        return isinstance(value, bool)

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

## 064e5dd4
verdict:

`click/tests/test_formatting.py:337`

```python
def test_truncating_docstring(runner):

    @click.command()
    @click.pass_context
    def cli(ctx):
        """First paragraph.

        This is a very long second
        paragraph and not correctly
        wrapped but it will be rewrapped.
        \x0c

        :param click.core.Context ctx: Click context.
        """
    result = runner.invoke(cli, ['--help'], terminal_width=60)
    assert not result.exception
    assert result.output.splitlines() == ['Usage: cli [OPTIONS]', '', '  First paragraph.', '', '  This is a very long second paragraph and not correctly', '  wrapped but it will be rewrapped.', '', 'Options:', '  --help  Show this message and exit.']
```

`click/tests/test_formatting.py:366`

```python
def test_truncating_docstring_no_help(runner):

    @click.command()
    @click.pass_context
    def cli(ctx):
        """
        \x0c

        This text should be truncated.
        """
    result = runner.invoke(cli, ['--help'], terminal_width=60)
    assert not result.exception
    assert result.output.splitlines() == ['Usage: cli [OPTIONS]', '', 'Options:', '  --help  Show this message and exit.']
```

## 20ca536a
verdict:

`flask/tests/test_blueprints.py:426`

```python
def test_template_filter_with_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    @bp.app_template_filter()
    def super_reverse(s):
        return s[::-1]
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

`flask/tests/test_blueprints.py:443`

```python
def test_template_filter_after_route_with_template(app, client):

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    bp = flask.Blueprint('bp', __name__)

    @bp.app_template_filter()
    def super_reverse(s):
        return s[::-1]
    app.register_blueprint(bp, url_prefix='/py')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

## ae643531
verdict:

`flask/tests/test_cli.py:502`

```python
def test_subdomain(self, runner):
    app = Flask(__name__, static_folder=None)
    app.add_url_rule('/a', subdomain='a', endpoint='a')
    app.add_url_rule('/b', subdomain='b', endpoint='b')
    cli = FlaskGroup(create_app=lambda: app)
    result = runner.invoke(cli, ['routes'])
    assert result.exit_code == 0
    assert 'Subdomain' in result.output
```

`flask/tests/test_cli.py:511`

```python
def test_host(self, runner):
    app = Flask(__name__, static_folder=None, host_matching=True)
    app.add_url_rule('/a', host='a', endpoint='a')
    app.add_url_rule('/b', host='b', endpoint='b')
    cli = FlaskGroup(create_app=lambda: app)
    result = runner.invoke(cli, ['routes'])
    assert result.exit_code == 0
    assert 'Host' in result.output
```

## 50fa361f
verdict:

`click/src/click/exceptions.py:241`

```python
def __init__(self, option_name: str, message: str | None=None, possibilities: cabc.Iterable[str] | None=None, ctx: Context | None=None) -> None:
    if message is None:
        message = _('No such option {name!r}.').format(name=option_name)
    super().__init__(message, ctx)
    self.option_name = option_name
    if possibilities:
        from difflib import get_close_matches
        possibilities_ = get_close_matches(option_name, possibilities)
    else:
        possibilities_ = None
    self.possibilities = possibilities_
```

`click/src/click/exceptions.py:277`

```python
def __init__(self, command_name: str, message: str | None=None, possibilities: cabc.Iterable[str] | None=None, ctx: Context | None=None) -> None:
    if message is None:
        message = _('No such command {name!r}.').format(name=command_name)
    super().__init__(message, ctx)
    self.command_name = command_name
    if possibilities:
        from difflib import get_close_matches
        possibilities_ = get_close_matches(command_name, possibilities)
    else:
        possibilities_ = None
    self.possibilities = possibilities_
```

## a6ba6103
verdict:

`flask/tests/test_templating.py:187`

```python
def test_template_filter_with_template(app, client):

    @app.template_filter()
    def super_reverse(s):
        return s[::-1]

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

`flask/tests/test_templating.py:214`

```python
def test_template_filter_with_name_and_template(app, client):

    @app.template_filter('super_reverse')
    def my_reverse(s):
        return s[::-1]

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

## fd8ac7f3
verdict:

`requests/tests/test_requests.py:299`

```python
def test_http_302_doesnt_change_head_to_get(self, httpbin):
    r = requests.head(httpbin('status', '302'), allow_redirects=True)
    assert r.status_code == 200
    assert r.request.method == 'HEAD'
    assert r.history[0].status_code == 302
    assert r.history[0].is_redirect
```

`requests/tests/test_requests.py:313`

```python
def test_http_303_doesnt_change_head_to_get(self, httpbin):
    r = requests.head(httpbin('status', '303'), allow_redirects=True)
    assert r.status_code == 200
    assert r.request.method == 'HEAD'
    assert r.history[0].status_code == 303
    assert r.history[0].is_redirect
```

## 3fd66c72
verdict:

`flask/src/flask/sansio/blueprints.py:504`

```python
def app_template_test(self, name: T_template_test | str | None=None) -> T_template_test | t.Callable[[T_template_test], T_template_test]:
    if callable(name):
        self.add_app_template_test(name)
        return name

    def decorator(f: T_template_test) -> T_template_test:
        self.add_app_template_test(f, name=name)
        return f
    return decorator
```

`flask/src/flask/sansio/blueprints.py:562`

```python
def app_template_global(self, name: T_template_global | str | None=None) -> T_template_global | t.Callable[[T_template_global], T_template_global]:
    if callable(name):
        self.add_app_template_global(name)
        return name

    def decorator(f: T_template_global) -> T_template_global:
        self.add_app_template_global(f, name=name)
        return f
    return decorator
```

## 24144c12
verdict:

`click/src/click/core.py:1487`

```python
def main(self, args: cabc.Sequence[str] | None=None, prog_name: str | None=None, complete_var: str | None=None, standalone_mode: t.Literal[True]=True, **extra: t.Any) -> t.NoReturn:
    ...
```

`click/src/click/core.py:1497`

```python
def main(self, args: cabc.Sequence[str] | None=None, prog_name: str | None=None, complete_var: str | None=None, standalone_mode: bool=..., **extra: t.Any) -> t.Any:
    ...
```

## be8fcbf3
verdict:

`click/tests/test_arguments.py:950`

```python
def test_nargs_star_ordering(runner):

    @click.command()
    @click.argument('a', nargs=-1)
    @click.argument('b')
    @click.argument('c')
    def cmd(a, b, c):
        for arg in (a, b, c):
            click.echo(arg)
    result = runner.invoke(cmd, ['a', 'b', 'c'])
    assert result.output.splitlines() == ["('a',)", 'b', 'c']
```

`click/tests/test_arguments.py:963`

```python
def test_nargs_specified_plus_star_ordering(runner):

    @click.command()
    @click.argument('a', nargs=-1)
    @click.argument('b')
    @click.argument('c', nargs=2)
    def cmd(a, b, c):
        for arg in (a, b, c):
            click.echo(arg)
    result = runner.invoke(cmd, ['a', 'b', 'c', 'd', 'e', 'f'])
    assert result.output.splitlines() == ["('a', 'b', 'c')", 'd', "('e', 'f')"]
```

## 64e77a6d
verdict:

`requests/tests/test_requests.py:1355`

```python
def test_cookie_as_dict_keys(self):
    key = 'some_cookie'
    value = 'some_value'
    key1 = 'some_cookie1'
    value1 = 'some_value1'
    jar = requests.cookies.RequestsCookieJar()
    jar.set(key, value)
    jar.set(key1, value1)
    keys = jar.keys()
    assert keys == list(keys)
    assert list(keys) == list(keys)
```

`requests/tests/test_requests.py:1387`

```python
def test_cookie_as_dict_items(self):
    key = 'some_cookie'
    value = 'some_value'
    key1 = 'some_cookie1'
    value1 = 'some_value1'
    jar = requests.cookies.RequestsCookieJar()
    jar.set(key, value)
    jar.set(key1, value1)
    items = jar.items()
    assert items == list(items)
    assert list(items) == list(items)
```

## a3db41da
verdict:

`requests/src/requests/api.py:117`

```python
def post(url: _t.UriType, data: _t.DataType=None, json: _t.JsonType=None, **kwargs: Unpack[_t.PostKwargs]) -> Response:
    return request('post', url, data=data, json=json, **kwargs)
```

`requests/src/requests/api.py:137`

```python
def put(url: _t.UriType, data: _t.DataType=None, **kwargs: Unpack[_t.DataKwargs]) -> Response:
    return request('put', url, data=data, **kwargs)
```

## 4215cb42
verdict:

`flask/tests/test_blueprints.py:619`

```python
def test_add_template_test_with_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    def boolean(value):
        return isinstance(value, bool)
    bp.add_app_template_test(boolean)
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

`flask/tests/test_blueprints.py:636`

```python
def test_template_test_with_name_and_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    @bp.app_template_test('boolean')
    def is_boolean(value):
        return isinstance(value, bool)
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

## a8b05991
verdict:

`flask/src/flask/sansio/blueprints.py:634`

```python
def teardown_app_request(self, f: T_teardown) -> T_teardown:
    self.record_once(lambda s: s.app.teardown_request_funcs.setdefault(None, []).append(f))
    return f
```

`flask/src/flask/sansio/blueprints.py:685`

```python
def app_url_defaults(self, f: T_url_defaults) -> T_url_defaults:
    self.record_once(lambda s: s.app.url_default_functions.setdefault(None, []).append(f))
    return f
```

## c3297f4d
verdict:

`flask/tests/test_blueprints.py:619`

```python
def test_add_template_test_with_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    def boolean(value):
        return isinstance(value, bool)
    bp.add_app_template_test(boolean)
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

`flask/tests/test_templating.py:332`

```python
def test_template_test_with_name_and_template(app, client):

    @app.template_test('boolean')
    def is_boolean(value):
        return isinstance(value, bool)

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

## 27cfd7d8
verdict:

`requests/tests/test_requests.py:1316`

```python
def test_cookie_as_dict_keeps_len(self):
    key = 'some_cookie'
    value = 'some_value'
    key1 = 'some_cookie1'
    value1 = 'some_value1'
    jar = requests.cookies.RequestsCookieJar()
    jar.set(key, value)
    jar.set(key1, value1)
    d1 = dict(jar)
    d2 = dict(jar.iteritems())
    d3 = dict(jar.items())
    assert len(jar) == 2
    assert len(d1) == 2
    assert len(d2) == 2
    assert len(d3) == 2
```

`requests/tests/test_requests.py:1336`

```python
def test_cookie_as_dict_keeps_items(self):
    key = 'some_cookie'
    value = 'some_value'
    key1 = 'some_cookie1'
    value1 = 'some_value1'
    jar = requests.cookies.RequestsCookieJar()
    jar.set(key, value)
    jar.set(key1, value1)
    d1 = dict(jar)
    d2 = dict(jar.iteritems())
    d3 = dict(jar.items())
    assert d1['some_cookie'] == 'some_value'
    assert d2['some_cookie'] == 'some_value'
    assert d3['some_cookie1'] == 'some_value1'
```

## 465befdd
verdict:

`click/tests/test_stream_lifecycle.py:340`

```python
def test_invoke_with_thread_pool_and_exit():

    @click.command()
    @click.argument('args', nargs=-1)
    def cli(**_kw):
        with ThreadPoolExecutor() as executor:
            executor.submit(lambda: None).result()
        raise SystemExit(1)
    runner = CliRunner()
    result = runner.invoke(cli, ['test'])
    assert result.exit_code == 1
```

`click/tests/test_stream_lifecycle.py:503`

```python
def test_stress_thread_pool_with_exit(_):

    @click.command()
    @click.argument('args', nargs=-1)
    def cli(**_kw):
        with ThreadPoolExecutor() as executor:
            executor.submit(lambda: None).result()
        raise SystemExit(1)
    runner = CliRunner()
    result = runner.invoke(cli, ['test'])
    assert result.exit_code == 1
```

## 60e75711
verdict:

`flask/src/flask/sansio/blueprints.py:673`

```python
def app_url_value_preprocessor(self, f: T_url_value_preprocessor) -> T_url_value_preprocessor:
    self.record_once(lambda s: s.app.url_value_preprocessors.setdefault(None, []).append(f))
    return f
```

`flask/src/flask/sansio/blueprints.py:685`

```python
def app_url_defaults(self, f: T_url_defaults) -> T_url_defaults:
    self.record_once(lambda s: s.app.url_default_functions.setdefault(None, []).append(f))
    return f
```

## 86ab79a8
verdict:

`flask/tests/test_blueprints.py:586`

```python
def test_template_test_with_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    @bp.app_template_test()
    def boolean(value):
        return isinstance(value, bool)
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

`flask/tests/test_templating.py:345`

```python
def test_add_template_test_with_name_and_template(app, client):

    def is_boolean(value):
        return isinstance(value, bool)
    app.add_template_test(is_boolean, 'boolean')

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

## 2a9f6192
verdict:

`flask/src/flask/templating.py:151`

```python
def render_template_string(source: str, **context: t.Any) -> str:
    ctx = app_ctx._get_current_object()
    template = ctx.app.jinja_env.from_string(source)
    return _render(ctx, template, context)
```

`flask/src/flask/templating.py:200`

```python
def stream_template_string(source: str, **context: t.Any) -> t.Iterator[str]:
    ctx = app_ctx._get_current_object()
    template = ctx.app.jinja_env.from_string(source)
    return _stream(ctx, template, context)
```

## b0a8b9d3
verdict:

`flask/tests/test_templating.py:200`

```python
def test_add_template_filter_with_template(app, client):

    def super_reverse(s):
        return s[::-1]
    app.add_template_filter(super_reverse)

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

`flask/tests/test_templating.py:227`

```python
def test_add_template_filter_with_name_and_template(app, client):

    def my_reverse(s):
        return s[::-1]
    app.add_template_filter(my_reverse, 'super_reverse')

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

## dbea9778
verdict:

`flask/tests/test_blueprints.py:413`

```python
def test_add_template_filter_with_name(app):
    bp = flask.Blueprint('bp', __name__)

    def my_reverse(s):
        return s[::-1]
    bp.add_app_template_filter(my_reverse, 'strrev')
    app.register_blueprint(bp, url_prefix='/py')
    assert 'strrev' in app.jinja_env.filters.keys()
    assert app.jinja_env.filters['strrev'] == my_reverse
    assert app.jinja_env.filters['strrev']('abcd') == 'dcba'
```

`flask/tests/test_templating.py:177`

```python
def test_add_template_filter_with_name(app):

    def my_reverse(s):
        return s[::-1]
    app.add_template_filter(my_reverse, 'strrev')
    assert 'strrev' in app.jinja_env.filters.keys()
    assert app.jinja_env.filters['strrev'] == my_reverse
    assert app.jinja_env.filters['strrev']('abcd') == 'dcba'
```

## 3b88876d
verdict:

`flask/tests/test_blueprints.py:636`

```python
def test_template_test_with_name_and_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    @bp.app_template_test('boolean')
    def is_boolean(value):
        return isinstance(value, bool)
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

`flask/tests/test_templating.py:318`

```python
def test_add_template_test_with_template(app, client):

    def boolean(value):
        return isinstance(value, bool)
    app.add_template_test(boolean)

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

## 07584f83
verdict:

`flask/tests/test_blueprints.py:459`

```python
def test_add_template_filter_with_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    def super_reverse(s):
        return s[::-1]
    bp.add_app_template_filter(super_reverse)
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

`flask/tests/test_templating.py:200`

```python
def test_add_template_filter_with_template(app, client):

    def super_reverse(s):
        return s[::-1]
    app.add_template_filter(super_reverse)

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

## 3b5c0d60
verdict:

`click/tests/test_types/test_Path.py:76`

```python
def _non_utf8_filenames_supported():
    with tempfile.TemporaryDirectory(prefix='click-pytest-') as tempdir:
        try:
            f = open(os.path.join(tempdir, '\udcff'), 'w')
        except OSError:
            return False
        f.close()
        return True
```

`click/tests/test_types/test_Path.py:147`

```python
def _non_utf8_filenames_supported():
    with tempfile.TemporaryDirectory(prefix='click-pytest-') as tempdir:
        try:
            f = open(os.path.join(tempdir, '\udcff'), 'w')
        except OSError:
            return False
        f.close()
        return True
```

## ac5e3fbd
verdict:

`requests/src/requests/api.py:137`

```python
def put(url: _t.UriType, data: _t.DataType=None, **kwargs: Unpack[_t.DataKwargs]) -> Response:
    return request('put', url, data=data, **kwargs)
```

`requests/src/requests/api.py:154`

```python
def patch(url: _t.UriType, data: _t.DataType=None, **kwargs: Unpack[_t.DataKwargs]) -> Response:
    return request('patch', url, data=data, **kwargs)
```

## 9e19ef41
verdict:

`flask/tests/test_helpers.py:188`

```python
def test_app_aborter_class():

    class MyAborter(werkzeug.exceptions.Aborter):
        pass

    class MyFlask(flask.Flask):
        aborter_class = MyAborter
    app = MyFlask(__name__)
    assert isinstance(app.aborter, MyAborter)
```

`flask/tests/test_templating.py:524`

```python
def test_custom_jinja_env():

    class CustomEnvironment(flask.templating.Environment):
        pass

    class CustomFlask(flask.Flask):
        jinja_environment = CustomEnvironment
    app = CustomFlask(__name__)
    assert isinstance(app.jinja_env, CustomEnvironment)
```

## 1f943df2
verdict:

`click/src/click/shell_completion.py:453`

```python
def get_completion_args(self) -> tuple[list[str], str]:
    cwords = split_arg_string(os.environ['COMP_WORDS'])
    cword = int(os.environ['COMP_CWORD'])
    args = cwords[1:cword]
    try:
        incomplete = cwords[cword]
    except IndexError:
        incomplete = ''
    return (args, incomplete)
```

`click/src/click/shell_completion.py:525`

```python
def get_completion_args(self) -> tuple[list[str], str]:
    cwords = split_arg_string(os.environ['COMP_WORDS'])
    cword = int(os.environ['COMP_CWORD'])
    args = cwords[1:cword]
    try:
        incomplete = cwords[cword]
    except IndexError:
        incomplete = ''
    return (args, incomplete)
```

## a188db21
verdict:

`flask/src/flask/sansio/app.py:671`

```python
def template_filter(self, name: T_template_filter | str | None=None) -> T_template_filter | t.Callable[[T_template_filter], T_template_filter]:
    if callable(name):
        self.add_template_filter(name)
        return name

    def decorator(f: T_template_filter) -> T_template_filter:
        self.add_template_filter(f, name=name)
        return f
    return decorator
```

`flask/src/flask/sansio/app.py:721`

```python
def template_test(self, name: T_template_test | str | None=None) -> T_template_test | t.Callable[[T_template_test], T_template_test]:
    if callable(name):
        self.add_template_test(name)
        return name

    def decorator(f: T_template_test) -> T_template_test:
        self.add_template_test(f, name=name)
        return f
    return decorator
```

## dc0ad42b
verdict:

`requests/tests/test_requests.py:617`

```python
def test_respect_proxy_env_on_send_self_prepared_request(self, httpbin):
    with override_environ(http_proxy=INVALID_PROXY):
        with pytest.raises(ProxyError):
            session = requests.Session()
            request = requests.Request('GET', httpbin())
            session.send(request.prepare())
```

`requests/tests/test_requests.py:624`

```python
def test_respect_proxy_env_on_send_session_prepared_request(self, httpbin):
    with override_environ(http_proxy=INVALID_PROXY):
        with pytest.raises(ProxyError):
            session = requests.Session()
            request = requests.Request('GET', httpbin())
            prepared = session.prepare_request(request)
            session.send(prepared)
```

## 5f7053ad
verdict:

`flask/tests/test_blueprints.py:426`

```python
def test_template_filter_with_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    @bp.app_template_filter()
    def super_reverse(s):
        return s[::-1]
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

`flask/tests/test_blueprints.py:459`

```python
def test_add_template_filter_with_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    def super_reverse(s):
        return s[::-1]
    bp.add_app_template_filter(super_reverse)
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

## a3e1b9a1
verdict:

`flask/src/flask/sansio/blueprints.py:614`

```python
def before_app_request(self, f: T_before_request) -> T_before_request:
    self.record_once(lambda s: s.app.before_request_funcs.setdefault(None, []).append(f))
    return f
```

`flask/src/flask/sansio/blueprints.py:673`

```python
def app_url_value_preprocessor(self, f: T_url_value_preprocessor) -> T_url_value_preprocessor:
    self.record_once(lambda s: s.app.url_value_preprocessors.setdefault(None, []).append(f))
    return f
```

## 9f76b029
verdict:

`requests/tests/test_requests.py:2059`

```python
def test_rewind_body_failed_seek(self):

    class BadFileObj:

        def __init__(self, data):
            self.data = data

        def tell(self):
            return 0

        def seek(self, pos, whence=0):
            raise OSError()

        def __iter__(self):
            return
    data = BadFileObj('the data')
    prep = requests.Request('GET', 'http://example.com', data=data).prepare()
    assert prep._body_position == 0
    with pytest.raises(UnrewindableBodyError) as e:
        requests.utils.rewind_body(prep)
    assert 'error occurred when rewinding request body' in str(e)
```

`requests/tests/test_requests.py:2082`

```python
def test_rewind_body_failed_tell(self):

    class BadFileObj:

        def __init__(self, data):
            self.data = data

        def tell(self):
            raise OSError()

        def __iter__(self):
            return
    data = BadFileObj('the data')
    prep = requests.Request('GET', 'http://example.com', data=data).prepare()
    assert prep._body_position is not None
    with pytest.raises(UnrewindableBodyError) as e:
        requests.utils.rewind_body(prep)
    assert 'Unable to rewind request body' in str(e)
```

## 47115122
verdict:

`flask/tests/test_templating.py:214`

```python
def test_template_filter_with_name_and_template(app, client):

    @app.template_filter('super_reverse')
    def my_reverse(s):
        return s[::-1]

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

`flask/tests/test_templating.py:227`

```python
def test_add_template_filter_with_name_and_template(app, client):

    def my_reverse(s):
        return s[::-1]
    app.add_template_filter(my_reverse, 'super_reverse')

    @app.route('/')
    def index():
        return flask.render_template('template_filter.html', value='abcd')
    rv = client.get('/')
    assert rv.data == b'dcba'
```

## c8c22517
verdict:

`requests/tests/test_requests.py:2959`

```python
def test_different_connection_pool_for_tls_settings_verify_bundle_expired_cert(self):

    def response_handler(sock):
        consume_socket_content(sock, timeout=0.5)
        sock.send(b'HTTP/1.1 200 OK\r\nContent-Length: 18\r\n\r\n\xff\xfe{\x00"\x00K0"\x00=\x00"\x00\xab0"\x00\r\n')
    s = requests.Session()
    close_server = threading.Event()
    server = TLSServer(handler=response_handler, wait_to_close_event=close_server, requests_to_handle=3, cert_chain='tests/certs/expired/server/server.pem', keyfile='tests/certs/expired/server/server.key')
    with server as (host, port):
        url = f'https://{host}:{port}'
        r1 = s.get(url, verify=False)
        assert r1.status_code == 200
        with pytest.raises(requests.exceptions.SSLError):
            s.get(url, verify='tests/certs/expired/ca/ca.crt')
        close_server.set()
    assert 2 == len(s.adapters['https://'].poolmanager.pools)
```

`requests/tests/test_requests.py:2992`

```python
def test_different_connection_pool_for_tls_settings_verify_bundle_unexpired_cert(self):

    def response_handler(sock):
        consume_socket_content(sock, timeout=0.5)
        sock.send(b'HTTP/1.1 200 OK\r\nContent-Length: 18\r\n\r\n\xff\xfe{\x00"\x00K0"\x00=\x00"\x00\xab0"\x00\r\n')
    s = requests.Session()
    close_server = threading.Event()
    server = TLSServer(handler=response_handler, wait_to_close_event=close_server, requests_to_handle=3, cert_chain='tests/certs/valid/server/server.pem', keyfile='tests/certs/valid/server/server.key')
    with server as (host, port):
        url = f'https://{host}:{port}'
        r1 = s.get(url, verify=False)
        assert r1.status_code == 200
        r2 = s.get(url, verify='tests/certs/valid/ca/ca.crt')
        assert r2.status_code == 200
        close_server.set()
    assert 2 == len(s.adapters['https://'].poolmanager.pools)
```

## d27cfb1a
verdict:

`flask/tests/test_blueprints.py:636`

```python
def test_template_test_with_name_and_template(app, client):
    bp = flask.Blueprint('bp', __name__)

    @bp.app_template_test('boolean')
    def is_boolean(value):
        return isinstance(value, bool)
    app.register_blueprint(bp, url_prefix='/py')

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

`flask/tests/test_templating.py:305`

```python
def test_template_test_with_template(app, client):

    @app.template_test()
    def boolean(value):
        return isinstance(value, bool)

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

## 93d5ef3c
verdict:

`click/tests/test_testing.py:16`

```python
def test_runner():

    @click.command()
    def test():
        i = _get_binary_stream('stdin')
        o = _get_binary_stream('stdout')
        while True:
            chunk = i.read(4096)
            if not chunk:
                break
            o.write(chunk)
            o.flush()
    runner = CliRunner()
    result = runner.invoke(test, input='Hello World!\n')
    assert not result.exception
    assert result.output == 'Hello World!\n'
```

`click/tests/test_testing.py:138`

```python
def test():
    i = _get_binary_stream('stdin')
    o = _get_binary_stream('stdout')
    while True:
        chunk = i.read(4096)
        if not chunk:
            break
        o.write(chunk)
        o.flush()
```

## ae5bc014
verdict:

`flask/tests/test_templating.py:332`

```python
def test_template_test_with_name_and_template(app, client):

    @app.template_test('boolean')
    def is_boolean(value):
        return isinstance(value, bool)

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

`flask/tests/test_templating.py:345`

```python
def test_add_template_test_with_name_and_template(app, client):

    def is_boolean(value):
        return isinstance(value, bool)
    app.add_template_test(is_boolean, 'boolean')

    @app.route('/')
    def index():
        return flask.render_template('template_test.html', value=False)
    rv = client.get('/')
    assert b'Success!' in rv.data
```

## 81ab4044
verdict:

`flask/src/flask/sansio/blueprints.py:450`

```python
def app_template_filter(self, name: T_template_filter | str | None=None) -> T_template_filter | t.Callable[[T_template_filter], T_template_filter]:
    if callable(name):
        self.add_app_template_filter(name)
        return name

    def decorator(f: T_template_filter) -> T_template_filter:
        self.add_app_template_filter(f, name=name)
        return f
    return decorator
```

`flask/src/flask/sansio/blueprints.py:504`

```python
def app_template_test(self, name: T_template_test | str | None=None) -> T_template_test | t.Callable[[T_template_test], T_template_test]:
    if callable(name):
        self.add_app_template_test(name)
        return name

    def decorator(f: T_template_test) -> T_template_test:
        self.add_app_template_test(f, name=name)
        return f
    return decorator
```
