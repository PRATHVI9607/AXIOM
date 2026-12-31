# Clone pairs to label (blind, one owner)

Write `clone`, `not` or `unsure` after each verdict line. clone = at least 70% of the
longer body's statements correspond one to one (names, literals or small edits may
differ), so a fix to one would likely be needed in the other.

## 699e71c7
verdict:

`django/django/contrib/postgres/operations.py:142`

```python
def database_backwards(self, app_label, schema_editor, from_state, to_state):
    self._ensure_not_in_transaction(schema_editor)
    model = from_state.apps.get_model(app_label, self.model_name)
    if self.allow_migrate_model(schema_editor.connection.alias, model):
        schema_editor.remove_index(model, self.index, concurrently=True)
```

`django/django/db/migrations/operations/special.py:191`

```python
def database_forwards(self, app_label, schema_editor, from_state, to_state):
    from_state.clear_delayed_apps_cache()
    if router.allow_migrate(schema_editor.connection.alias, app_label, **self.hints):
        self.code(from_state.apps, schema_editor)
```

## da3ea212
verdict:

`django/django/db/migrations/loader.py:46`

```python
def __init__(self, connection, load=True, ignore_no_migrations=False, replace_migrations=True):
    self.connection = connection
    self.disk_migrations = None
    self.applied_migrations = None
    self.ignore_no_migrations = ignore_no_migrations
    self.replace_migrations = replace_migrations
    if load:
        self.build_graph()
```

`django/django/template/context.py:144`

```python
def __init__(self, dict_=None, autoescape=True, use_l10n=None, use_tz=None):
    self.autoescape = autoescape
    self.use_l10n = use_l10n
    self.use_tz = use_tz
    self.template_name = 'unknown'
    self.render_context = RenderContext()
    self.template = None
    super().__init__(dict_)
```

## 88163f83
verdict:

`django/django/contrib/admin/checks.py:1027`

```python
def _check_list_filter(self, obj):
    if not isinstance(obj.list_filter, (list, tuple)):
        return must_be('a list or tuple', option='list_filter', obj=obj, id='admin.E112')
    else:
        return list(chain.from_iterable((self._check_list_filter_item(obj, item, 'list_filter[%d]' % index) for index, item in enumerate(obj.list_filter))))
```

`django/django/contrib/admin/checks.py:1135`

```python
def _check_list_editable(self, obj):
    if not isinstance(obj.list_editable, (list, tuple)):
        return must_be('a list or tuple', option='list_editable', obj=obj, id='admin.E120')
    else:
        return list(chain.from_iterable((self._check_list_editable_item(obj, item, 'list_editable[%d]' % index) for index, item in enumerate(obj.list_editable))))
```

## 3895cb32
verdict:

`django/django/db/models/constraints.py:201`

```python
def _get_check_sql(self, model, schema_editor):
    query = Query(model=model, alias_cols=False)
    where = query.build_where(self.condition)
    compiler = query.get_compiler(connection=schema_editor.connection)
    sql, params = where.as_sql(compiler, schema_editor.connection)
    return sql % tuple((schema_editor.quote_value(p) for p in params))
```

`django/django/db/models/indexes.py:177`

```python
def _get_condition_sql(self, model, schema_editor):
    if self.condition is None:
        return None
    query = Query(model=model, alias_cols=False)
    where = query.build_where(self.condition)
    compiler = query.get_compiler(connection=schema_editor.connection)
    sql, params = where.as_sql(compiler, schema_editor.connection)
    return sql % tuple((schema_editor.quote_value(p) for p in params))
```

## 72b7fc32
verdict:

`django/django/db/migrations/autodetector.py:1460`

```python
def generate_added_indexes(self):
    for (app_label, model_name), alt_indexes in self.altered_indexes.items():
        dependencies = self._get_dependencies_for_model(app_label, model_name)
        for index in alt_indexes['added_indexes']:
            self.add_operation(app_label, operations.AddIndex(model_name=model_name, index=index), dependencies=dependencies)
```

`django/django/db/migrations/autodetector.py:1585`

```python
def generate_added_constraints(self):
    for (app_label, model_name), alt_constraints in self.altered_constraints.items():
        dependencies = self._get_dependencies_for_model(app_label, model_name)
        for constraint in alt_constraints['added_constraints']:
            self.add_operation(app_label, operations.AddConstraint(model_name=model_name, constraint=constraint), dependencies=dependencies)
```

## bd63e935
verdict:

`django/django/contrib/postgres/indexes.py:183`

```python
def deconstruct(self):
    path, args, kwargs = super().deconstruct()
    if self.buffering is not None:
        kwargs['buffering'] = self.buffering
    if self.fillfactor is not None:
        kwargs['fillfactor'] = self.fillfactor
    return (path, args, kwargs)
```

`django/django/db/models/fields/related.py:408`

```python
def deconstruct(self):
    name, path, args, kwargs = super().deconstruct()
    if self._limit_choices_to:
        kwargs['limit_choices_to'] = self._limit_choices_to
    if self._related_name is not None:
        kwargs['related_name'] = self._related_name
    if self._related_query_name is not None:
        kwargs['related_query_name'] = self._related_query_name
    return (name, path, args, kwargs)
```

## 38189e3d
verdict:

`django/django/db/models/fields/related.py:559`

```python
def __init__(self, to, on_delete, from_fields, to_fields, rel=None, related_name=None, related_query_name=None, limit_choices_to=None, parent_link=False, swappable=True, **kwargs):
    if rel is None:
        rel = self.rel_class(self, to, related_name=related_name, related_query_name=related_query_name, limit_choices_to=limit_choices_to, parent_link=parent_link, on_delete=on_delete)
    super().__init__(rel=rel, related_name=related_name, related_query_name=related_query_name, limit_choices_to=limit_choices_to, **kwargs)
    self.from_fields = from_fields
    self.to_fields = to_fields
    self.swappable = swappable
```

`django/django/db/models/fields/related.py:1477`

```python
def __init__(self, to, related_name=None, related_query_name=None, limit_choices_to=None, symmetrical=None, through=None, through_fields=None, db_constraint=True, db_table=None, swappable=True, **kwargs):
    try:
        to._meta
    except AttributeError:
        if not isinstance(to, str):
            raise TypeError('%s(%r) is invalid. First parameter to ManyToManyField must be either a model, a model name, or the string %r' % (self.__class__.__name__, to, RECURSIVE_RELATIONSHIP_CONSTANT))
    if symmetrical is None:
        symmetrical = to == RECURSIVE_RELATIONSHIP_CONSTANT
    if through is not None and db_table is not None:
        raise ValueError('Cannot specify a db_table if an intermediary model is used.')
    kwargs['rel'] = self.rel_class(self, to, related_name=related_name, related_query_name=related_query_name, limit_choices_to=limit_choices_to, symmetrical=symmetrical, through=through, through_fields=through_fields, db_constraint=db_constraint)
    self.has_null_arg = 'null' in kwargs
    super().__init__(related_name=related_name, related_query_name=related_query_name, limit_choices_to=limit_choices_to, **kwargs)
    self.db_table = db_table
    self.swappable = swappable
```

## eef44cd3
verdict:

`django/django/contrib/admin/checks.py:696`

```python
def _check_prepopulated_fields_value(self, obj, val, label):
    if not isinstance(val, (list, tuple)):
        return must_be('a list or tuple', option=label, obj=obj, id='admin.E029')
    else:
        return list(chain.from_iterable((self._check_prepopulated_fields_value_item(obj, subfield_name, '%s[%r]' % (label, index)) for index, subfield_name in enumerate(val))))
```

`django/django/contrib/admin/checks.py:936`

```python
def _check_list_display(self, obj):
    if not isinstance(obj.list_display, (list, tuple)):
        return must_be('a list or tuple', option='list_display', obj=obj, id='admin.E107')
    else:
        return list(chain.from_iterable((self._check_list_display_item(obj, item, 'list_display[%d]' % index) for index, item in enumerate(obj.list_display))))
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

## 88471543
verdict:

`click/src/click/_compat.py:456`

```python
def __init__(self, f: t.IO[t.Any], tmp_filename: str, real_filename: str) -> None:
    self._f = f
    self._tmp_filename = tmp_filename
    self._real_filename = real_filename
    self.closed = False
```

`click/src/click/shell_completion.py:306`

```python
def __init__(self, cli: Command, ctx_args: cabc.MutableMapping[str, t.Any], prog_name: str, complete_var: str) -> None:
    self.cli = cli
    self.ctx_args = ctx_args
    self.prog_name = prog_name
    self.complete_var = complete_var
```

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

## 46395665
verdict:

`django/django/contrib/contenttypes/management/commands/remove_stale_contenttypes.py:13`

```python
def add_arguments(self, parser):
    parser.add_argument('--noinput', '--no-input', action='store_false', dest='interactive', help='Tells Django to NOT prompt the user for input of any kind.')
    parser.add_argument('--database', default=DEFAULT_DB_ALIAS, choices=tuple(connections), help='Nominates the database to use. Defaults to the "default" database.')
    parser.add_argument('--include-stale-apps', action='store_true', default=False, help='Deletes stale content types including ones from previously installed apps that have been removed from INSTALLED_APPS.')
```

`django/django/core/management/commands/createcachetable.py:24`

```python
def add_arguments(self, parser):
    parser.add_argument('args', metavar='table_name', nargs='*', help='Deprecated: configure cache tables in settings.CACHES instead. Optional table names. Otherwise, settings.CACHES is used to find cache tables.')
    parser.add_argument('--database', default=DEFAULT_DB_ALIAS, choices=tuple(connections), help='Nominates a database onto which the cache tables will be installed. Defaults to the "default" database.')
    parser.add_argument('--dry-run', action='store_true', help='Does not create the table, just prints the SQL that would be run.')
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

## 65794f90
verdict:

`django/django/db/migrations/operations/fields.py:174`

```python
def database_forwards(self, app_label, schema_editor, from_state, to_state):
    from_model = from_state.apps.get_model(app_label, self.model_name)
    if self.allow_migrate_model(schema_editor.connection.alias, from_model):
        schema_editor.remove_field(from_model, from_model._meta.get_field(self.name))
```

`django/django/db/migrations/operations/fields.py:181`

```python
def database_backwards(self, app_label, schema_editor, from_state, to_state):
    to_model = to_state.apps.get_model(app_label, self.model_name)
    if self.allow_migrate_model(schema_editor.connection.alias, to_model):
        from_model = from_state.apps.get_model(app_label, self.model_name)
        schema_editor.add_field(from_model, to_model._meta.get_field(self.name))
```

## 3e3fc341
verdict:

`PyGoat/challenge/labs/bopla_lab/app.py:67`

```python
def login():
    global current_user
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        if username in users and users[username]['password'] == password:
            current_user = {'username': username, 'role': users[username]['role']}
            return redirect(url_for('dashboard'))
        else:
            return render_template('login.html', error='Invalid credentials')
    return render_template('login.html')
```

`PyGoat/dockerized_labs/crypto_failure_lab/app.py:34`

```python
def lab1():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        password_hash = hashlib.md5(password.encode()).hexdigest()
        if username in LAB1_USERS and LAB1_USERS[username] == password_hash:
            return render_template('lab1.html', user=username, success=True)
        else:
            return render_template('lab1.html', success=False, failure=True)
    return render_template('lab1.html')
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

## 90e11914
verdict:

`django/django/views/generic/dates.py:34`

```python
def get_year(self):
    year = self.year
    if year is None:
        try:
            year = self.kwargs['year']
        except KeyError:
            try:
                year = self.request.GET['year']
            except KeyError:
                raise Http404(_('No year specified'))
    return year
```

`django/django/views/generic/dates.py:137`

```python
def get_day(self):
    day = self.day
    if day is None:
        try:
            day = self.kwargs['day']
        except KeyError:
            try:
                day = self.request.GET['day']
            except KeyError:
                raise Http404(_('No day specified'))
    return day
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

## 4644c485
verdict:

`axiom-9a4f54a/axiom/api/insights.py:123`

```python
async def get_cycles(level: str=Query('file', pattern='^(file|function)$'), project: Project=Depends(get_owned_project)) -> list[dict[str, Any]]:
    root = project.root_path
    return await _cached(project, 'cycles', (level,), lambda g, f: present_cycles(insights.cycles(g, level=level), level, root))
```

`axiom-9a4f54a/axiom/api/insights.py:175`

```python
async def get_clones(min_tokens: int=Query(40, ge=10, le=5000), project: Project=Depends(get_owned_project)) -> list[dict[str, Any]]:
    root = project.root_path
    return await _cached(project, 'clones', (min_tokens,), lambda g, f: present_clones(insights.clones(f, min_tokens=min_tokens), f, root))
```

## e27fbbff
verdict:

`django/django/contrib/postgres/indexes.py:100`

```python
def deconstruct(self):
    path, args, kwargs = super().deconstruct()
    if self.autosummarize is not None:
        kwargs['autosummarize'] = self.autosummarize
    if self.pages_per_range is not None:
        kwargs['pages_per_range'] = self.pages_per_range
    return (path, args, kwargs)
```

`django/django/contrib/postgres/indexes.py:183`

```python
def deconstruct(self):
    path, args, kwargs = super().deconstruct()
    if self.buffering is not None:
        kwargs['buffering'] = self.buffering
    if self.fillfactor is not None:
        kwargs['fillfactor'] = self.fillfactor
    return (path, args, kwargs)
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

## 1df7dd92
verdict:

`django/django/db/models/fields/__init__.py:1748`

```python
def __init__(self, verbose_name=None, name=None, max_digits=None, decimal_places=None, **kwargs):
    self.max_digits, self.decimal_places = (max_digits, decimal_places)
    super().__init__(verbose_name, name, **kwargs)
```

`django/django/forms/fields.py:410`

```python
def __init__(self, *, max_value=None, min_value=None, max_digits=None, decimal_places=None, **kwargs):
    self.max_digits, self.decimal_places = (max_digits, decimal_places)
    super().__init__(max_value=max_value, min_value=min_value, **kwargs)
    self.validators.append(validators.DecimalValidator(max_digits, decimal_places))
```

## 9c9b482e
verdict:

`django/django/contrib/admin/checks.py:883`

```python
def _check_inlines(self, obj):
    if not isinstance(obj.inlines, (list, tuple)):
        return must_be('a list or tuple', option='inlines', obj=obj, id='admin.E103')
    else:
        return list(chain.from_iterable((self._check_inlines_item(obj, item, 'inlines[%d]' % index) for index, item in enumerate(obj.inlines))))
```

`django/django/contrib/admin/checks.py:1135`

```python
def _check_list_editable(self, obj):
    if not isinstance(obj.list_editable, (list, tuple)):
        return must_be('a list or tuple', option='list_editable', obj=obj, id='admin.E120')
    else:
        return list(chain.from_iterable((self._check_list_editable_item(obj, item, 'list_editable[%d]' % index) for index, item in enumerate(obj.list_editable))))
```

## ae690301
verdict:

`django/django/contrib/postgres/aggregates/general.py:36`

```python
def __init__(self, expression, **extra):
    warnings.warn('The PostgreSQL-specific BitAnd function is deprecated. Use django.db.models.aggregates.BitAnd instead.', category=RemovedInDjango2028Warning, stacklevel=2)
    super().__init__(expression, **extra)
```

`django/django/contrib/postgres/aggregates/general.py:47`

```python
def __init__(self, expression, **extra):
    warnings.warn('The PostgreSQL-specific BitOr function is deprecated. Use django.db.models.aggregates.BitOr instead.', category=RemovedInDjango2028Warning, stacklevel=2)
    super().__init__(expression, **extra)
```

## 22be2c28
verdict:

`django/django/core/serializers/xml_serializer.py:234`

```python
def __init__(self, stream_or_string, *, using=DEFAULT_DB_ALIAS, ignorenonexistent=False, **options):
    super().__init__(stream_or_string, **options)
    self.handle_forward_references = options.pop('handle_forward_references', False)
    self.event_stream = pulldom.parse(self.stream, self._make_parser())
    self.db = using
    self.ignore = ignorenonexistent
```

`django/django/utils/text.py:100`

```python
def __init__(self, *, length, replacement, convert_charrefs=True):
    super().__init__(convert_charrefs=convert_charrefs)
    self.tags = deque()
    self.output = []
    self.remaining = length
    self.replacement = replacement
```

## 9e7fd2a0
verdict:

`django/django/contrib/gis/db/backends/mysql/schema.py:51`

```python
def _alter_field(self, model, old_field, new_field, old_type, new_type, old_db_params, new_db_params, strict=False):
    super()._alter_field(model, old_field, new_field, old_type, new_type, old_db_params, new_db_params, strict=strict)
    old_field_spatial_index = isinstance(old_field, GeometryField) and old_field.spatial_index and (not old_field.null)
    new_field_spatial_index = isinstance(new_field, GeometryField) and new_field.spatial_index and (not new_field.null)
    if not old_field_spatial_index and new_field_spatial_index:
        self.execute(self._create_spatial_index_sql(model, new_field))
    elif old_field_spatial_index and (not new_field_spatial_index):
        self.execute(self._delete_spatial_index_sql(model, old_field))
```

`django/django/contrib/gis/db/backends/postgis/schema.py:62`

```python
def _alter_field(self, model, old_field, new_field, old_type, new_type, old_db_params, new_db_params, strict=False):
    super()._alter_field(model, old_field, new_field, old_type, new_type, old_db_params, new_db_params, strict=strict)
    old_field_spatial_index = isinstance(old_field, BaseSpatialField) and old_field.spatial_index
    new_field_spatial_index = isinstance(new_field, BaseSpatialField) and new_field.spatial_index
    if not old_field_spatial_index and new_field_spatial_index:
        self.execute(self._create_spatial_index_sql(model, new_field))
    elif old_field_spatial_index and (not new_field_spatial_index):
        self.execute(self._delete_spatial_index_sql(model, old_field))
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

## d26328fe
verdict:

`django/django/db/models/fields/tuple_lookups.py:192`

```python
def get_fallback_sql(self, compiler, connection):
    self.process_rhs(compiler, connection)
    lookups = itertools.cycle([GreaterThan, Exact])
    connectors = itertools.cycle([OR, AND])
    cols_list = [col for col in self.lhs for _ in range(2)]
    vals_list = [val for val in self.rhs for _ in range(2)]
    cols_iter = iter(cols_list[:-1])
    vals_iter = iter(vals_list[:-1])
    col = next(cols_iter)
    val = next(vals_iter)
    lookup = next(lookups)
    connector = next(connectors)
    root = node = WhereNode([lookup(col, val)], connector=connector)
    for col, val in zip(cols_iter, vals_iter):
        lookup = next(lookups)
        connector = next(connectors)
        child = WhereNode([lookup(col, val)], connector=connector)
        node.children.append(child)
        node = child
    return root.as_sql(compiler, connection)
```

`django/django/db/models/fields/tuple_lookups.py:220`

```python
def get_fallback_sql(self, compiler, connection):
    self.process_rhs(compiler, connection)
    lookups = itertools.cycle([GreaterThan, Exact])
    connectors = itertools.cycle([OR, AND])
    cols_list = [col for col in self.lhs for _ in range(2)]
    vals_list = [val for val in self.rhs for _ in range(2)]
    cols_iter = iter(cols_list)
    vals_iter = iter(vals_list)
    col = next(cols_iter)
    val = next(vals_iter)
    lookup = next(lookups)
    connector = next(connectors)
    root = node = WhereNode([lookup(col, val)], connector=connector)
    for col, val in zip(cols_iter, vals_iter):
        lookup = next(lookups)
        connector = next(connectors)
        child = WhereNode([lookup(col, val)], connector=connector)
        node.children.append(child)
        node = child
    return root.as_sql(compiler, connection)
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

## 0bdde7e2
verdict:

`django/django/contrib/gis/db/backends/mysql/operations.py:136`

```python
def get_geometry_converter(self, expression):
    read = wkb_r().read
    srid = expression.output_field.srid
    if srid == -1:
        srid = None
    geom_class = expression.output_field.geom_class

    def converter(value, expression, connection):
        if value is not None:
            geom = GEOSGeometryBase(read(memoryview(value), max_geom_collections=None), geom_class)
            if srid:
                geom.srid = srid
            return geom
    return converter
```

`django/django/contrib/gis/db/backends/oracle/operations.py:238`

```python
def get_geometry_converter(self, expression):
    read = wkb_r().read
    srid = expression.output_field.srid
    if srid == -1:
        srid = None
    geom_class = expression.output_field.geom_class

    def converter(value, expression, connection):
        if value is not None:
            geom = GEOSGeometryBase(read(memoryview(value.read()), max_geom_collections=None), geom_class)
            if srid:
                geom.srid = srid
            return geom
    return converter
```

## 54dac61e
verdict:

`django/django/contrib/gis/measure.py:120`

```python
def __iadd__(self, other):
    if isinstance(other, self.__class__):
        self.standard += other.standard
        return self
    else:
        raise TypeError('%(class)s must be added with %(class)s' % {'class': pretty_name(self)})
```

`django/django/contrib/gis/measure.py:190`

```python
def __itruediv__(self, other):
    if isinstance(other, NUMERIC_TYPES):
        self.standard /= float(other)
        return self
    else:
        raise TypeError('%(class)s must be divided with number' % {'class': pretty_name(self)})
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

## 65e098e4
verdict:

`django/django/db/migrations/operations/fields.py:112`

```python
def database_forwards(self, app_label, schema_editor, from_state, to_state):
    to_model = to_state.apps.get_model(app_label, self.model_name)
    if self.allow_migrate_model(schema_editor.connection.alias, to_model):
        from_model = from_state.apps.get_model(app_label, self.model_name)
        field = to_model._meta.get_field(self.name)
        if not self.preserve_default:
            field.default = self.field.default
        schema_editor.add_field(from_model, field)
        if not self.preserve_default:
            field.default = NOT_PROVIDED
```

`django/django/db/migrations/operations/fields.py:236`

```python
def database_forwards(self, app_label, schema_editor, from_state, to_state):
    to_model = to_state.apps.get_model(app_label, self.model_name)
    if self.allow_migrate_model(schema_editor.connection.alias, to_model):
        from_model = from_state.apps.get_model(app_label, self.model_name)
        from_field = from_model._meta.get_field(self.name)
        to_field = to_model._meta.get_field(self.name)
        if not self.preserve_default:
            to_field.default = self.field.default
        schema_editor.alter_field(from_model, from_field, to_field)
        if not self.preserve_default:
            to_field.default = NOT_PROVIDED
```

## b0af3f74
verdict:

`django/django/db/models/sql/query.py:161`

```python
def __init__(self, sql, using, params=()):
    self.params = params
    self.sql = sql
    self.using = using
    self.cursor = None
    self.low_mark, self.high_mark = (0, None)
    self.annotation_select = {}
```

`django/django/urls/resolvers.py:195`

```python
def __init__(self, regex, name=None, is_endpoint=False):
    self._regex = regex
    self._regex_dict = {}
    self._is_endpoint = is_endpoint
    self.name = name
    self.converters = {}
```

## 8e7e8542
verdict:

`django/django/core/management/commands/migrate.py:24`

```python
def add_arguments(self, parser):
    parser.add_argument('app_label', nargs='?', help='App label of an application to synchronize the state.')
    parser.add_argument('migration_name', nargs='?', help='Database state will be brought to the state after that migration. Use the name "zero" to unapply all migrations.')
    parser.add_argument('--noinput', '--no-input', action='store_false', dest='interactive', help='Tells Django to NOT prompt the user for input of any kind.')
    parser.add_argument('--database', default=DEFAULT_DB_ALIAS, choices=tuple(connections), help='Nominates a database to synchronize. Defaults to the "default" database.')
    parser.add_argument('--fake', action='store_true', help='Mark migrations as run without actually running them.')
    parser.add_argument('--fake-initial', action='store_true', help='Detect if tables already exist and fake-apply initial migrations if so. Make sure that the current database schema matches your initial migration before using this flag. Django will only check for an existing table name.')
    parser.add_argument('--plan', action='store_true', help='Shows a list of the migration actions that will be performed.')
    parser.add_argument('--run-syncdb', action='store_true', help='Creates tables for apps without migrations.')
    parser.add_argument('--check', action='store_true', dest='check_unapplied', help='Exits with a non-zero status if unapplied migrations exist and does not actually apply migrations.')
    parser.add_argument('--prune', action='store_true', dest='prune', help='Delete nonexistent migrations from the django_migrations table.')
```

`django/django/core/management/commands/showmigrations.py:13`

```python
def add_arguments(self, parser):
    parser.add_argument('app_label', nargs='*', help='App labels of applications to limit the output to.')
    parser.add_argument('--database', default=DEFAULT_DB_ALIAS, choices=tuple(connections), help='Nominates a database to show migrations for. Defaults to the "default" database.')
    formats = parser.add_mutually_exclusive_group()
    formats.add_argument('--list', '-l', action='store_const', dest='format', const='list', help='Shows a list of all migrations and which are applied. With a verbosity level of 2 or above, the applied datetimes will be included.')
    formats.add_argument('--plan', '-p', action='store_const', dest='format', const='plan', help='Shows all migrations in the order they will be applied. With a verbosity level of 2 or above all direct migration dependencies and reverse dependencies (run_before) will be included.')
    parser.set_defaults(format='list')
```

## 27ec7377
verdict:

`django/django/db/models/functions/datetime.py:270`

```python
def __init__(self, expression, output_field=None, tzinfo=None, **extra):
    self.tzinfo = tzinfo
    super().__init__(expression, output_field=output_field, **extra)
```

`django/django/db/models/functions/datetime.py:371`

```python
def __init__(self, expression, kind, output_field=None, tzinfo=None, **extra):
    self.kind = kind
    super().__init__(expression, output_field=output_field, tzinfo=tzinfo, **extra)
```

## 5d404c11
verdict:

`django/django/core/serializers/xml_serializer.py:554`

```python
def __init__(self, name, value, base, sysid, pubid, notation_name):
    super().__init__()
    self.name = name
    self.value = value
    self.base = base
    self.sysid = sysid
    self.pubid = pubid
    self.notation_name = notation_name
```

`django/django/core/serializers/xml_serializer.py:571`

```python
def __init__(self, context, base, sysid, pubid):
    super().__init__()
    self.context = context
    self.base = base
    self.sysid = sysid
    self.pubid = pubid
```

## 27dc3a22
verdict:

`django/django/contrib/postgres/forms/array.py:19`

```python
def __init__(self, base_field, *, delimiter=',', max_length=None, min_length=None, **kwargs):
    self.base_field = base_field
    self.delimiter = delimiter
    super().__init__(**kwargs)
    if min_length is not None:
        self.min_length = min_length
        self.validators.append(ArrayMinLengthValidator(int(min_length)))
    if max_length is not None:
        self.max_length = max_length
        self.validators.append(ArrayMaxLengthValidator(int(max_length)))
```

`django/django/forms/fields.py:279`

```python
def __init__(self, *, max_length=None, min_length=None, strip=True, empty_value='', **kwargs):
    self.max_length = max_length
    self.min_length = min_length
    self.strip = strip
    self.empty_value = empty_value
    super().__init__(**kwargs)
    if min_length is not None:
        self.validators.append(validators.MinLengthValidator(int(min_length)))
    if max_length is not None:
        self.validators.append(validators.MaxLengthValidator(int(max_length)))
    self.validators.append(validators.ProhibitNullCharactersValidator())
```

## 92fba55f
verdict:

`django/django/contrib/admin/checks.py:518`

```python
def _check_filter_vertical(self, obj):
    if not isinstance(obj.filter_vertical, (list, tuple)):
        return must_be('a list or tuple', option='filter_vertical', obj=obj, id='admin.E017')
    else:
        return list(chain.from_iterable((self._check_filter_item(obj, field_name, 'filter_vertical[%d]' % index) for index, field_name in enumerate(obj.filter_vertical))))
```

`django/django/contrib/admin/checks.py:781`

```python
def _check_readonly_fields(self, obj):
    if obj.readonly_fields == ():
        return []
    elif not isinstance(obj.readonly_fields, (list, tuple)):
        return must_be('a list or tuple', option='readonly_fields', obj=obj, id='admin.E034')
    else:
        return list(chain.from_iterable((self._check_readonly_fields_item(obj, field_name, 'readonly_fields[%d]' % index) for index, field_name in enumerate(obj.readonly_fields))))
```

## 270c296e
verdict:

`requests/src/requests/api.py:137`

```python
def put(url: _t.UriType, data: _t.DataType=None, **kwargs: Unpack[_t.DataKwargs]) -> Response:
    return request('put', url, data=data, **kwargs)
```

`requests/src/requests/sessions.py:684`

```python
def head(self, url: _t.UriType, **kwargs: Unpack[_t.RequestKwargs]) -> Response:
    kwargs.setdefault('allow_redirects', False)
    return self.request('HEAD', url, **kwargs)
```

## f945c710
verdict:

`django/django/db/backends/oracle/operations.py:580`

```python
def adapt_datetimefield_value(self, value):
    if value is None:
        return None
    if timezone.is_aware(value):
        if settings.USE_TZ:
            value = timezone.make_naive(value, self.connection.timezone)
        else:
            raise ValueError('Oracle backend does not support timezone-aware datetimes when USE_TZ is False.')
    return Oracle_datetime.from_datetime(value)
```

`django/django/db/backends/sqlite3/operations.py:245`

```python
def adapt_datetimefield_value(self, value):
    if value is None:
        return None
    if timezone.is_aware(value):
        if settings.USE_TZ:
            value = timezone.make_naive(value, self.connection.timezone)
        else:
            raise ValueError('SQLite backend does not support timezone-aware datetimes when USE_TZ is False.')
    return str(value)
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

## 549fde4c
verdict:

`django/django/http/request.py:659`

```python
def __setitem__(self, key, value):
    self._assert_mutable()
    key = bytes_to_text(key, self.encoding)
    value = bytes_to_text(value, self.encoding)
    super().__setitem__(key, value)
```

`django/django/http/request.py:710`

```python
def setdefault(self, key, default=None):
    self._assert_mutable()
    key = bytes_to_text(key, self.encoding)
    default = bytes_to_text(default, self.encoding)
    return super().setdefault(key, default)
```

## 63e44d7f
verdict:

`django/django/db/migrations/state.py:210`

```python
def _remove_option(self, app_label, model_name, option_name, obj_name):
    model_state = self.models[app_label, model_name]
    objs = model_state.options[option_name]
    model_state.options[option_name] = [obj for obj in objs if obj.name != obj_name]
    self.reload_model(app_label, model_name, delay=True)
```

`django/django/db/migrations/state.py:216`

```python
def _alter_option(self, app_label, model_name, option_name, obj_name, alt_obj):
    model_state = self.models[app_label, model_name]
    objs = model_state.options[option_name]
    model_state.options[option_name] = [obj if obj.name != obj_name else alt_obj for obj in objs]
    self.reload_model(app_label, model_name, delay=True)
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

## f4ec07f5
verdict:

`django/django/contrib/gis/gdal/geometries.py:147`

```python
def __setstate__(self, state):
    wkb, srs = state
    ptr = capi.from_wkb(wkb, None, byref(c_void_p()), len(wkb))
    if not ptr:
        raise GDALException('Invalid OGRGeometry loaded from pickled state.')
    self.ptr = ptr
    self.srs = srs
```

`django/django/contrib/gis/geos/geometry.py:117`

```python
def __setstate__(self, state):
    wkb, srid = state
    ptr = self._from_pickle_wkb(wkb)
    if not ptr:
        raise GEOSException('Invalid Geometry loaded from pickled state.')
    self.ptr = ptr
    self._post_init()
    self.srid = srid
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

## d0e356d6
verdict:

`django/django/forms/fields.py:371`

```python
def to_python(self, value):
    value = super(IntegerField, self).to_python(value)
    if value in self.empty_values:
        return None
    if self.localize:
        value = formats.sanitize_separators(value)
    try:
        value = float(value)
    except (ValueError, TypeError):
        raise ValidationError(self.error_messages['invalid'], code='invalid')
    return value
```

`django/django/forms/fields.py:423`

```python
def to_python(self, value):
    if value in self.empty_values:
        return None
    if self.localize:
        value = formats.sanitize_separators(value)
    try:
        value = Decimal(str(value))
    except DecimalException:
        raise ValidationError(self.error_messages['invalid'], code='invalid')
    return value
```

## 7e6e0f48
verdict:

`django/django/contrib/admin/checks.py:883`

```python
def _check_inlines(self, obj):
    if not isinstance(obj.inlines, (list, tuple)):
        return must_be('a list or tuple', option='inlines', obj=obj, id='admin.E103')
    else:
        return list(chain.from_iterable((self._check_inlines_item(obj, item, 'inlines[%d]' % index) for index, item in enumerate(obj.inlines))))
```

`django/django/contrib/admin/checks.py:1340`

```python
def _check_extra(self, obj):
    if not isinstance(obj.extra, int):
        return must_be('an integer', option='extra', obj=obj, id='admin.E203')
    else:
        return []
```

## f2e86311
verdict:

`django/django/db/migrations/operations/fields.py:306`

```python
def database_forwards(self, app_label, schema_editor, from_state, to_state):
    to_model = to_state.apps.get_model(app_label, self.model_name)
    if self.allow_migrate_model(schema_editor.connection.alias, to_model):
        from_model = from_state.apps.get_model(app_label, self.model_name)
        schema_editor.alter_field(from_model, from_model._meta.get_field(self.old_name), to_model._meta.get_field(self.new_name))
```

`django/django/db/migrations/operations/models.py:1211`

```python
def database_forwards(self, app_label, schema_editor, from_state, to_state):
    model = to_state.apps.get_model(app_label, self.model_name)
    if self.allow_migrate_model(schema_editor.connection.alias, model):
        from_model_state = from_state.models[app_label, self.model_name_lower]
        constraint = from_model_state.get_constraint_by_name(self.name)
        schema_editor.remove_constraint(model, constraint)
```

## 85095d82
verdict:

`PyGoat/challenge/tests.py:47`

```python
def test_start_failure_removes_container(self, get_client):
    container = self._mock_run(get_client)
    container.ports = {}
    self.assertEqual(self.client.post('/challenge/do-it-fast').status_code, 500)
    container.remove.assert_called_once_with(force=True)
    self.assertFalse(UserChallenge.objects.exists())
```

`PyGoat/scoring/tests.py:150`

```python
def test_dashboard_and_nav_show_score(self):
    self._start()
    self._submit('flag{secret}')
    pts = LabScore.objects.get().final_score
    self.assertContains(self.client.get('/scoring/dashboard/'), 'do-it-fast')
    self.assertContains(self.client.get('/'), f'{pts} pts')
```

## c189889e
verdict:

`django/django/contrib/admin/checks.py:1289`

```python
def check(self, inline_obj, **kwargs):
    parent_model = inline_obj.parent_model
    return [*super().check(inline_obj), *self._check_relation(inline_obj, parent_model), *self._check_exclude_of_parent_model(inline_obj, parent_model), *self._check_extra(inline_obj), *self._check_max_num(inline_obj), *self._check_min_num(inline_obj), *self._check_formset(inline_obj)]
```

`django/django/db/models/fields/related.py:124`

```python
def check(self, **kwargs):
    return [*super().check(**kwargs), *self._check_related_name_is_valid(), *self._check_related_query_name_is_valid(), *self._check_relation_model_exists(), *self._check_referencing_to_swapped_model(), *self._check_clashes()]
```

## 44757c91
verdict:

`django/django/core/management/commands/check.py:13`

```python
def add_arguments(self, parser):
    parser.add_argument('args', metavar='app_label', nargs='*')
    parser.add_argument('--tag', '-t', action='append', dest='tags', help='Run only checks labeled with given tag.')
    parser.add_argument('--list-tags', action='store_true', help='List available tags. Specify --deploy to include available deployment tags.')
    parser.add_argument('--deploy', action='store_true', help='Check deployment settings.')
    parser.add_argument('--fail-level', default='ERROR', choices=['CRITICAL', 'ERROR', 'WARNING', 'INFO', 'DEBUG'], help='Message level that will cause the command to exit with a non-zero status. Default is ERROR.')
    parser.add_argument('--database', action='append', choices=tuple(connections), dest='databases', help='Run database related checks against these aliases.')
```

`django/django/core/management/commands/dumpdata.py:36`

```python
def add_arguments(self, parser):
    parser.add_argument('args', metavar='app_label[.ModelName]', nargs='*', help='Restricts dumped data to the specified app_label or app_label.ModelName.')
    parser.add_argument('--format', default='json', help='Specifies the output serialization format for fixtures.')
    parser.add_argument('--indent', type=int, help='Specifies the indent level to use when pretty-printing output.')
    parser.add_argument('--database', default=DEFAULT_DB_ALIAS, choices=tuple(connections), help='Nominates a specific database to dump fixtures from. Defaults to the "default" database.')
    parser.add_argument('-e', '--exclude', action='append', default=[], help='An app_label or app_label.ModelName to exclude (use multiple --exclude to exclude multiple apps/models).')
    parser.add_argument('--natural-foreign', action='store_true', dest='use_natural_foreign_keys', help='Use natural foreign keys if they are available.')
    parser.add_argument('--natural-primary', action='store_true', dest='use_natural_primary_keys', help='Use natural primary keys if they are available.')
    parser.add_argument('-a', '--all', action='store_true', dest='use_base_manager', help="Use Django's base manager to dump all models stored in the database, including those that would otherwise be filtered or modified by a custom manager.")
    parser.add_argument('--pks', dest='primary_keys', help='Only dump objects with given primary keys. Accepts a comma-separated list of keys. This option only works when you specify one model.')
    parser.add_argument('-o', '--output', help='Specifies file to which the output is written.')
```

## fdb1bd09
verdict:

`django/django/contrib/flatpages/forms.py:30`

```python
def __init__(self, *args, **kwargs):
    super().__init__(*args, **kwargs)
    if not self._trailing_slash_required():
        self.fields['url'].help_text = _('Example: “/about/contact”. Make sure to have a leading slash.')
```

`django/django/contrib/postgres/fields/ranges.py:58`

```python
def __init__(self, *args, **kwargs):
    if 'default_bounds' in kwargs:
        raise TypeError(f"Cannot use 'default_bounds' with {self.__class__.__name__}.")
    if hasattr(self, 'base_field'):
        self.base_field = self.base_field()
    super().__init__(*args, **kwargs)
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

## be91a46f
verdict:

`django/django/core/management/commands/createcachetable.py:24`

```python
def add_arguments(self, parser):
    parser.add_argument('args', metavar='table_name', nargs='*', help='Deprecated: configure cache tables in settings.CACHES instead. Optional table names. Otherwise, settings.CACHES is used to find cache tables.')
    parser.add_argument('--database', default=DEFAULT_DB_ALIAS, choices=tuple(connections), help='Nominates a database onto which the cache tables will be installed. Defaults to the "default" database.')
    parser.add_argument('--dry-run', action='store_true', help='Does not create the table, just prints the SQL that would be run.')
```

`django/django/core/management/commands/optimizemigration.py:18`

```python
def add_arguments(self, parser):
    parser.add_argument('app_label', help='App label of the application to optimize the migration for.')
    parser.add_argument('migration_name', help='Migration name to optimize the operations for.')
    parser.add_argument('--check', action='store_true', help='Exit with a non-zero status if the migration can be optimized.')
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

## 93d7b839
verdict:

`django/django/contrib/admin/checks.py:875`

```python
def _check_save_on_top(self, obj):
    if not isinstance(obj.save_on_top, bool):
        return must_be('a boolean', option='save_on_top', obj=obj, id='admin.E102')
    else:
        return []
```

`django/django/contrib/admin/checks.py:1368`

```python
def _check_formset(self, obj):
    if not _issubclass(obj.formset, BaseModelFormSet):
        return must_inherit_from(parent='BaseModelFormSet', option='formset', obj=obj, id='admin.E206')
    else:
        return []
```

## 4cb0343a
verdict:

`django/django/db/models/fields/tuple_lookups.py:248`

```python
def get_fallback_sql(self, compiler, connection):
    self.process_rhs(compiler, connection)
    lookups = itertools.cycle([LessThan, Exact])
    connectors = itertools.cycle([OR, AND])
    cols_list = [col for col in self.lhs for _ in range(2)]
    vals_list = [val for val in self.rhs for _ in range(2)]
    cols_iter = iter(cols_list[:-1])
    vals_iter = iter(vals_list[:-1])
    col = next(cols_iter)
    val = next(vals_iter)
    lookup = next(lookups)
    connector = next(connectors)
    root = node = WhereNode([lookup(col, val)], connector=connector)
    for col, val in zip(cols_iter, vals_iter):
        lookup = next(lookups)
        connector = next(connectors)
        child = WhereNode([lookup(col, val)], connector=connector)
        node.children.append(child)
        node = child
    return root.as_sql(compiler, connection)
```

`django/django/db/models/fields/tuple_lookups.py:276`

```python
def get_fallback_sql(self, compiler, connection):
    self.process_rhs(compiler, connection)
    lookups = itertools.cycle([LessThan, Exact])
    connectors = itertools.cycle([OR, AND])
    cols_list = [col for col in self.lhs for _ in range(2)]
    vals_list = [val for val in self.rhs for _ in range(2)]
    cols_iter = iter(cols_list)
    vals_iter = iter(vals_list)
    col = next(cols_iter)
    val = next(vals_iter)
    lookup = next(lookups)
    connector = next(connectors)
    root = node = WhereNode([lookup(col, val)], connector=connector)
    for col, val in zip(cols_iter, vals_iter):
        lookup = next(lookups)
        connector = next(connectors)
        child = WhereNode([lookup(col, val)], connector=connector)
        node.children.append(child)
        node = child
    return root.as_sql(compiler, connection)
```

## 56ee5185
verdict:

`django/django/contrib/postgres/fields/ranges.py:165`

```python
def deconstruct(self):
    name, path, args, kwargs = super().deconstruct()
    if self.default_bounds and self.default_bounds != CANONICAL_RANGE_BOUNDS:
        kwargs['default_bounds'] = self.default_bounds
    return (name, path, args, kwargs)
```

`django/django/db/models/fields/__init__.py:1354`

```python
def deconstruct(self):
    name, path, args, kwargs = super().deconstruct()
    if self.db_collation:
        kwargs['db_collation'] = self.db_collation
    return (name, path, args, kwargs)
```

## 207a781a
verdict:

`django/django/core/serializers/xml_serializer.py:571`

```python
def __init__(self, context, base, sysid, pubid):
    super().__init__()
    self.context = context
    self.base = base
    self.sysid = sysid
    self.pubid = pubid
```

`django/django/db/models/fields/files.py:20`

```python
def __init__(self, instance, field, name):
    super().__init__(None, name)
    self.instance = instance
    self.field = field
    self.storage = field.storage
    self._committed = True
```

## a4b2d8cb
verdict:

`django/django/db/backends/oracle/operations.py:163`

```python
def datetime_extract_sql(self, lookup_type, sql, params, tzname):
    sql, params = self._convert_sql_to_tz(sql, params, tzname)
    if lookup_type == 'second':
        return (f'FLOOR(EXTRACT(SECOND FROM {sql}))', params)
    return self.date_extract_sql(lookup_type, sql, params)
```

`django/django/db/backends/postgresql/operations.py:128`

```python
def datetime_extract_sql(self, lookup_type, sql, params, tzname):
    sql, params = self._convert_sql_to_tz(sql, params, tzname)
    if lookup_type == 'second':
        return (f'EXTRACT(SECOND FROM DATE_TRUNC(%s, {sql}))', ('second', *params))
    return self.date_extract_sql(lookup_type, sql, params)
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

## dc71784a
verdict:

`django/django/contrib/postgres/operations.py:176`

```python
def __init__(self, name, locale, *, provider='libc', deterministic=True):
    self.name = name
    self.locale = locale
    self.provider = provider
    self.deterministic = deterministic
```

`django/django/core/serializers/xml_serializer.py:571`

```python
def __init__(self, context, base, sysid, pubid):
    super().__init__()
    self.context = context
    self.base = base
    self.sysid = sysid
    self.pubid = pubid
```

## 776dd09b
verdict:

`django/django/contrib/gis/db/models/functions.py:274`

```python
def as_oracle(self, compiler, connection, **extra_context):
    clone = self.copy()
    clone.set_source_expressions([self.get_source_expressions()[0]])
    return super(BoundingCircle, clone).as_oracle(compiler, connection, **extra_context)
```

`django/django/contrib/gis/db/models/functions.py:384`

```python
def as_oracle(self, compiler, connection, **extra_context):
    source_expressions = self.get_source_expressions()
    clone = self.copy()
    clone.set_source_expressions(source_expressions[:1])
    return super(FromWKB, clone).as_sql(compiler, connection, **extra_context)
```

## b7c93f03
verdict:

`django/django/db/migrations/operations/special.py:77`

```python
def __init__(self, sql, reverse_sql=None, state_operations=None, hints=None, elidable=False):
    self.sql = sql
    self.reverse_sql = reverse_sql
    self.state_operations = state_operations or []
    self.hints = hints or {}
    self.elidable = elidable
```

`django/django/db/models/fields/reverse_related.py:40`

```python
def __init__(self, field, to, related_name=None, related_query_name=None, limit_choices_to=None, parent_link=False, on_delete=None):
    self.field = field
    self.model = to
    self.related_name = related_name
    self.related_query_name = related_query_name
    self.limit_choices_to = {} if limit_choices_to is None else limit_choices_to
    self.parent_link = parent_link
    self.on_delete = on_delete
    self.symmetrical = False
    self.multiple = True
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

## f96407fa
verdict:

`django/django/core/serializers/json.py:75`

```python
def _handle_object(self, obj):
    try:
        yield from super()._handle_object(obj)
    except (GeneratorExit, DeserializationError):
        raise
    except Exception as exc:
        raise DeserializationError(f'Error deserializing object: {exc}') from exc
```

`django/django/core/serializers/jsonl.py:52`

```python
def _handle_object(self, obj):
    try:
        yield from super()._handle_object(obj)
    except (GeneratorExit, DeserializationError):
        raise
    except Exception as exc:
        raise DeserializationError(f'Error deserializing object: {exc}') from exc
```

## 74762ff5
verdict:

`django/django/contrib/postgres/indexes.py:207`

```python
def deconstruct(self):
    path, args, kwargs = super().deconstruct()
    if self.fillfactor is not None:
        kwargs['fillfactor'] = self.fillfactor
    return (path, args, kwargs)
```

`django/django/contrib/postgres/indexes.py:227`

```python
def deconstruct(self):
    path, args, kwargs = super().deconstruct()
    if self.fillfactor is not None:
        kwargs['fillfactor'] = self.fillfactor
    return (path, args, kwargs)
```

## 5c088347
verdict:

`django/django/core/files/uploadhandler.py:105`

```python
def new_file(self, field_name, file_name, content_type, content_length, charset=None, content_type_extra=None):
    self.field_name = field_name
    self.file_name = file_name
    self.content_type = content_type
    self.content_length = content_length
    self.charset = charset
    self.content_type_extra = content_type_extra
```

`django/django/template/base.py:377`

```python
def __init__(self, token_type, contents, position=None, lineno=None, raw_contents=None):
    self.token_type = token_type
    self.contents = contents
    self.lineno = lineno
    self.position = position
    self.raw_contents = raw_contents
```

## fe391137
verdict:

`django/django/contrib/admin/checks.py:1099`

```python
def _check_list_select_related(self, obj):
    if not isinstance(obj.list_select_related, (bool, list, tuple)):
        return must_be('a boolean, tuple or list', option='list_select_related', obj=obj, id='admin.E117')
    else:
        return []
```

`django/django/contrib/admin/checks.py:1340`

```python
def _check_extra(self, obj):
    if not isinstance(obj.extra, int):
        return must_be('an integer', option='extra', obj=obj, id='admin.E203')
    else:
        return []
```

## 0cd27708
verdict:

`django/django/contrib/postgres/indexes.py:127`

```python
def deconstruct(self):
    path, args, kwargs = super().deconstruct()
    if self.fillfactor is not None:
        kwargs['fillfactor'] = self.fillfactor
    if self.deduplicate_items is not None:
        kwargs['deduplicate_items'] = self.deduplicate_items
    return (path, args, kwargs)
```

`django/django/contrib/postgres/indexes.py:156`

```python
def deconstruct(self):
    path, args, kwargs = super().deconstruct()
    if self.fastupdate is not None:
        kwargs['fastupdate'] = self.fastupdate
    if self.gin_pending_list_limit is not None:
        kwargs['gin_pending_list_limit'] = self.gin_pending_list_limit
    return (path, args, kwargs)
```

## 76ae57d0
verdict:

`django/django/utils/encoding.py:20`

```python
def smart_str(s, encoding='utf-8', strings_only=False, errors='strict'):
    if isinstance(s, Promise):
        return s
    return force_str(s, encoding, strings_only, errors)
```

`django/django/utils/encoding.py:75`

```python
def smart_bytes(s, encoding='utf-8', strings_only=False, errors='strict'):
    if isinstance(s, Promise):
        return s
    return force_bytes(s, encoding, strings_only, errors)
```

## 5e6a1290
verdict:

`django/django/contrib/gis/db/models/functions.py:216`

```python
def __init__(self, expression, version=2, precision=8, **extra):
    expressions = [version, expression]
    if precision is not None:
        expressions.append(self._handle_param(precision, 'precision', int))
    super().__init__(*expressions, **extra)
```

`django/django/contrib/gis/db/models/functions.py:570`

```python
def __init__(self, expression, angle, origin=None, **extra):
    expressions = [expression, self._handle_param(angle, 'angle', NUMERIC_TYPES)]
    if origin is not None:
        if not isinstance(origin, Point):
            raise TypeError('origin argument must be a Point')
        expressions.append(Value(origin.wkt, output_field=GeometryField()))
    super().__init__(*expressions, **extra)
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

## e1e85110
verdict:

`django/django/contrib/gis/measure.py:109`

```python
def __add__(self, other):
    if isinstance(other, self.__class__):
        return self.__class__(default_unit=self._default_unit, **{self.STANDARD_UNIT: self.standard + other.standard})
    else:
        raise TypeError('%(class)s must be added with %(class)s' % {'class': pretty_name(self)})
```

`django/django/contrib/gis/measure.py:129`

```python
def __sub__(self, other):
    if isinstance(other, self.__class__):
        return self.__class__(default_unit=self._default_unit, **{self.STANDARD_UNIT: self.standard - other.standard})
    else:
        raise TypeError('%(class)s must be subtracted from %(class)s' % {'class': pretty_name(self)})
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

## fd1b3685
verdict:

`django/django/contrib/admin/widgets.py:158`

```python
def __init__(self, rel, admin_site, attrs=None, using=None):
    self.rel = rel
    self.admin_site = admin_site
    self.db = using
    super().__init__(attrs)
```

`django/django/db/migrations/questioner.py:298`

```python
def __init__(self, defaults=None, specified_apps=None, dry_run=None, verbosity=1, log=None):
    self.verbosity = verbosity
    self.log = log
    super().__init__(defaults=defaults, specified_apps=specified_apps, dry_run=dry_run)
```

## 3ac8981b
verdict:

`django/django/db/models/fields/reverse_related.py:40`

```python
def __init__(self, field, to, related_name=None, related_query_name=None, limit_choices_to=None, parent_link=False, on_delete=None):
    self.field = field
    self.model = to
    self.related_name = related_name
    self.related_query_name = related_query_name
    self.limit_choices_to = {} if limit_choices_to is None else limit_choices_to
    self.parent_link = parent_link
    self.on_delete = on_delete
    self.symmetrical = False
    self.multiple = True
```

`django/django/db/models/query.py:2484`

```python
def __init__(self, raw_query, model=None, query=None, params=(), translations=None, using=None, hints=None, fetch_mode=DEFAULT_FETCH_MODE):
    self.raw_query = raw_query
    self.model = model
    self._db = using
    self._hints = hints or {}
    self.query = query or sql.RawQuery(sql=raw_query, using=self.db, params=params)
    self.params = params
    self.translations = translations or {}
    self._result_cache = None
    self._prefetch_related_lookups = ()
    self._prefetch_done = False
    self._fetch_mode = fetch_mode
```

## 448fa5ff
verdict:

`django/django/contrib/admin/checks.py:867`

```python
def _check_save_as(self, obj):
    if not isinstance(obj.save_as, bool):
        return must_be('a boolean', option='save_as', obj=obj, id='admin.E101')
    else:
        return []
```

`django/django/contrib/admin/checks.py:1340`

```python
def _check_extra(self, obj):
    if not isinstance(obj.extra, int):
        return must_be('an integer', option='extra', obj=obj, id='admin.E203')
    else:
        return []
```

## c4eb7b47
verdict:

`django/django/core/mail/message.py:225`

```python
def __init__(self, _subtype='mixed', boundary=None, _subparts=None, encoding=None, **_params):
    self.encoding = encoding
    MIMEMultipart.__init__(self, _subtype, boundary, _subparts, **_params)
```

`django/django/template/response.py:150`

```python
def __init__(self, request, template, context=None, content_type=None, status=None, charset=None, using=None, headers=None):
    super().__init__(template, context, content_type, status, charset, using, headers=headers)
    self._request = request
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

## f1fa1dfa
verdict:

`django/django/db/models/fields/__init__.py:1883`

```python
def deconstruct(self):
    name, path, args, kwargs = super().deconstruct()
    if self.max_digits is not None:
        kwargs['max_digits'] = self.max_digits
    if self.decimal_places is not None:
        kwargs['decimal_places'] = self.decimal_places
    return (name, path, args, kwargs)
```

`django/django/db/models/fields/related.py:408`

```python
def deconstruct(self):
    name, path, args, kwargs = super().deconstruct()
    if self._limit_choices_to:
        kwargs['limit_choices_to'] = self._limit_choices_to
    if self._related_name is not None:
        kwargs['related_name'] = self._related_name
    if self._related_query_name is not None:
        kwargs['related_query_name'] = self._related_query_name
    return (name, path, args, kwargs)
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

## 7c232d13
verdict:

`django/django/contrib/messages/storage/base.py:57`

```python
def __init__(self, request, *args, **kwargs):
    self.request = request
    self._queued_messages = []
    self.used = False
    self.added_new = False
    super().__init__(*args, **kwargs)
```

`django/django/template/loader_tags.py:166`

```python
def __init__(self, template, *args, extra_context=None, isolated_context=False, **kwargs):
    self.template = template
    self.extra_context = extra_context or {}
    self.isolated_context = isolated_context
    super().__init__(*args, **kwargs)
```

## 491c0206
verdict:

`django/django/template/defaultfilters.py:785`

```python
def date(value, arg=None):
    if value in (None, ''):
        return ''
    try:
        return formats.date_format(value, arg)
    except AttributeError:
        try:
            return format(value, arg)
        except AttributeError:
            return ''
```

`django/django/template/defaultfilters.py:799`

```python
def time(value, arg=None):
    if value in (None, ''):
        return ''
    try:
        return formats.time_format(value, arg)
    except (AttributeError, TypeError):
        try:
            return time_format(value, arg)
        except (AttributeError, TypeError):
            return ''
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

## ff1134d7
verdict:

`django/django/contrib/admin/checks.py:363`

```python
def _check_fieldsets(self, obj):
    if obj.fieldsets is None:
        return []
    elif not isinstance(obj.fieldsets, (list, tuple)):
        return must_be('a list or tuple', option='fieldsets', obj=obj, id='admin.E007')
    else:
        seen_fields = []
        return list(chain.from_iterable((self._check_fieldsets_item(obj, fieldset, 'fieldsets[%d]' % index, seen_fields) for index, fieldset in enumerate(obj.fieldsets))))
```

`django/django/contrib/admin/checks.py:883`

```python
def _check_inlines(self, obj):
    if not isinstance(obj.inlines, (list, tuple)):
        return must_be('a list or tuple', option='inlines', obj=obj, id='admin.E103')
    else:
        return list(chain.from_iterable((self._check_inlines_item(obj, item, 'inlines[%d]' % index) for index, item in enumerate(obj.inlines))))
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

## 17f97797
verdict:

`django/django/db/models/fields/related.py:559`

```python
def __init__(self, to, on_delete, from_fields, to_fields, rel=None, related_name=None, related_query_name=None, limit_choices_to=None, parent_link=False, swappable=True, **kwargs):
    if rel is None:
        rel = self.rel_class(self, to, related_name=related_name, related_query_name=related_query_name, limit_choices_to=limit_choices_to, parent_link=parent_link, on_delete=on_delete)
    super().__init__(rel=rel, related_name=related_name, related_query_name=related_query_name, limit_choices_to=limit_choices_to, **kwargs)
    self.from_fields = from_fields
    self.to_fields = to_fields
    self.swappable = swappable
```

`django/django/db/models/fields/reverse_related.py:267`

```python
def __init__(self, field, to, field_name, related_name=None, related_query_name=None, limit_choices_to=None, parent_link=False, on_delete=None):
    super().__init__(field, to, related_name=related_name, related_query_name=related_query_name, limit_choices_to=limit_choices_to, parent_link=parent_link, on_delete=on_delete)
    self.field_name = field_name
```

## ec1ecfc0
verdict:

`django/django/contrib/admin/templatetags/admin_filters.py:44`

```python
def list_formatter(item_list, tabs=1):
    nonlocal item_count
    indent = '\t' * tabs
    output = []
    for item, children in _walk_items(item_list):
        sublist = ''
        item_count += 1
        should_display_item = has_unlimited_items or 0 < item_count <= max_items
        if children:
            sublist = '\n%s<ul>\n%s\n%s</ul>\n%s' % (indent, list_formatter(children, tabs + 1), indent, indent)
        if should_display_item:
            output.append('%s<li>%s%s</li>' % (indent, escaper(item), sublist))
    return '\n'.join(output)
```

`django/django/template/defaultfilters.py:723`

```python
def list_formatter(item_list, tabs=1):
    indent = '\t' * tabs
    output = []
    for item, children in _walk_items(item_list):
        sublist = ''
        if children:
            sublist = '\n%s<ul>\n%s\n%s</ul>\n%s' % (indent, list_formatter(children, tabs + 1), indent, indent)
        output.append('%s<li>%s%s</li>' % (indent, escaper(item), sublist))
    return '\n'.join(output)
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

## 038604fa
verdict:

`django/django/contrib/contenttypes/fields.py:830`

```python
def create(self, **kwargs):
    self._remove_prefetched_objects()
    kwargs[self.content_type_field_name] = self.content_type
    kwargs[self.object_id_field_name] = self.pk_val
    db = router.db_for_write(self.model, instance=self.instance)
    return super().using(db).create(**kwargs)
```

`django/django/contrib/contenttypes/fields.py:857`

```python
def update_or_create(self, **kwargs):
    kwargs[self.content_type_field_name] = self.content_type
    kwargs[self.object_id_field_name] = self.pk_val
    db = router.db_for_write(self.model, instance=self.instance)
    return super().using(db).update_or_create(**kwargs)
```

## edc509dc
verdict:

`django/django/contrib/admin/checks.py:509`

```python
def _check_form(self, obj):
    if not _issubclass(obj.form, BaseModelForm):
        return must_inherit_from(parent='BaseModelForm', option='form', obj=obj, id='admin.E016')
    else:
        return []
```

`django/django/contrib/admin/checks.py:1115`

```python
def _check_list_per_page(self, obj):
    if not isinstance(obj.list_per_page, int):
        return must_be('an integer', option='list_per_page', obj=obj, id='admin.E118')
    else:
        return []
```

## 28bff83e
verdict:

`django/django/contrib/postgres/indexes.py:69`

```python
def deconstruct(self):
    path, args, kwargs = super().deconstruct()
    if self.length is not None:
        kwargs['length'] = self.length
    if self.columns:
        kwargs['columns'] = self.columns
    return (path, args, kwargs)
```

`django/django/db/models/fields/__init__.py:1883`

```python
def deconstruct(self):
    name, path, args, kwargs = super().deconstruct()
    if self.max_digits is not None:
        kwargs['max_digits'] = self.max_digits
    if self.decimal_places is not None:
        kwargs['decimal_places'] = self.decimal_places
    return (name, path, args, kwargs)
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

## 7b772cc5
verdict:

`django/django/core/management/commands/compilemessages.py:37`

```python
def add_arguments(self, parser):
    parser.add_argument('--locale', '-l', action='append', default=[], help='Locale(s) to process (e.g. de_AT). Default is to process all. Can be used multiple times.')
    parser.add_argument('--exclude', '-x', action='append', default=[], help='Locales to exclude. Default is none. Can be used multiple times.')
    parser.add_argument('--use-fuzzy', '-f', dest='fuzzy', action='store_true', help='Use fuzzy translations.')
    parser.add_argument('--ignore', '-i', action='append', dest='ignore_patterns', default=[], metavar='PATTERN', help='Ignore directories matching this glob-style pattern. Use multiple times to ignore more.')
```

`django/scripts/manage_translations.py:340`

```python
def add_common_arguments(parser):
    parser.add_argument('-r', '--resources', action='append', help='limit operation to the specified resources')
    parser.add_argument('-l', '--languages', action='append', help='limit operation to the specified languages')
    parser.add_argument('-v', '--verbosity', default=1, type=int, choices=[0, 1, 2, 3], help='Verbosity level; 0=minimal output, 1=normal output, 2=verbose output, 3=very verbose output')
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

## 44db6e4a
verdict:

`django/django/core/management/commands/optimizemigration.py:18`

```python
def add_arguments(self, parser):
    parser.add_argument('app_label', help='App label of the application to optimize the migration for.')
    parser.add_argument('migration_name', help='Migration name to optimize the operations for.')
    parser.add_argument('--check', action='store_true', help='Exit with a non-zero status if the migration can be optimized.')
```

`django/django/core/management/commands/sendtestemail.py:15`

```python
def add_arguments(self, parser):
    parser.add_argument('email', nargs='*', help='One or more email addresses to send a test email to.')
    parser.add_argument('--managers', action='store_true', help='Send a test email to the addresses specified in settings.MANAGERS.')
    parser.add_argument('--admins', action='store_true', help='Send a test email to the addresses specified in settings.ADMINS.')
    parser.add_argument('--using', default=None, help="Specify the MAILERS alias to use for sending the test email. Defaults to 'default'.")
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

## 33980570
verdict:

`django/django/db/models/aggregates.py:232`

```python
def as_sql(self, compiler, connection, **extra_context):
    if not connection.features.supports_any_value:
        raise NotSupportedError('ANY_VALUE is not supported on this database backend.')
    return super().as_sql(compiler, connection, **extra_context)
```

`django/django/db/models/functions/json.py:69`

```python
def as_sql(self, compiler, connection, **extra_context):
    if not connection.features.has_json_object_function:
        raise NotSupportedError('JSONObject() is not supported on this database backend.')
    return super().as_sql(compiler, connection, **extra_context)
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

## 6130639d
verdict:

`django/django/core/management/commands/shell.py:26`

```python
def add_arguments(self, parser):
    parser.add_argument('--no-startup', action='store_true', help='When using plain Python, ignore the PYTHONSTARTUP environment variable and ~/.pythonrc.py script.')
    parser.add_argument('--no-imports', action='store_true', help='Disable automatic imports of models.')
    parser.add_argument('-i', '--interface', choices=self.shells, help='Specify an interactive interpreter interface. Available options: "ipython", "bpython", and "python"')
    parser.add_argument('-c', '--command', help='Instead of opening an interactive shell, run a command as Django and exit.')
```

`django/django/core/management/commands/showmigrations.py:13`

```python
def add_arguments(self, parser):
    parser.add_argument('app_label', nargs='*', help='App labels of applications to limit the output to.')
    parser.add_argument('--database', default=DEFAULT_DB_ALIAS, choices=tuple(connections), help='Nominates a database to show migrations for. Defaults to the "default" database.')
    formats = parser.add_mutually_exclusive_group()
    formats.add_argument('--list', '-l', action='store_const', dest='format', const='list', help='Shows a list of all migrations and which are applied. With a verbosity level of 2 or above, the applied datetimes will be included.')
    formats.add_argument('--plan', '-p', action='store_const', dest='format', const='plan', help='Shows all migrations in the order they will be applied. With a verbosity level of 2 or above all direct migration dependencies and reverse dependencies (run_before) will be included.')
    parser.set_defaults(format='list')
```

## a8954ae6
verdict:

`django/django/contrib/admin/checks.py:196`

```python
def _check_autocomplete_fields(self, obj):
    if not isinstance(obj.autocomplete_fields, (list, tuple)):
        return must_be('a list or tuple', option='autocomplete_fields', obj=obj, id='admin.E036')
    else:
        return list(chain.from_iterable([self._check_autocomplete_fields_item(obj, field_name, 'autocomplete_fields[%d]' % index) for index, field_name in enumerate(obj.autocomplete_fields)]))
```

`django/django/contrib/admin/checks.py:534`

```python
def _check_filter_horizontal(self, obj):
    if not isinstance(obj.filter_horizontal, (list, tuple)):
        return must_be('a list or tuple', option='filter_horizontal', obj=obj, id='admin.E018')
    else:
        return list(chain.from_iterable((self._check_filter_item(obj, field_name, 'filter_horizontal[%d]' % index) for index, field_name in enumerate(obj.filter_horizontal))))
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

## e8b4832e
verdict:

`click/src/click/_winconsole.py:232`

```python
def _get_text_stdout(buffer_stream: t.BinaryIO) -> t.TextIO:
    text_stream = _NonClosingTextIOWrapper(io.BufferedWriter(_WindowsConsoleWriter(STDOUT_HANDLE)), 'utf-16-le', 'strict', line_buffering=True)
    return t.cast(t.TextIO, ConsoleStream(text_stream, buffer_stream))
```

`click/src/click/_winconsole.py:242`

```python
def _get_text_stderr(buffer_stream: t.BinaryIO) -> t.TextIO:
    text_stream = _NonClosingTextIOWrapper(io.BufferedWriter(_WindowsConsoleWriter(STDERR_HANDLE)), 'utf-16-le', 'strict', line_buffering=True)
    return t.cast(t.TextIO, ConsoleStream(text_stream, buffer_stream))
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

## 14742438
verdict:

`django/django/core/management/commands/compilemessages.py:37`

```python
def add_arguments(self, parser):
    parser.add_argument('--locale', '-l', action='append', default=[], help='Locale(s) to process (e.g. de_AT). Default is to process all. Can be used multiple times.')
    parser.add_argument('--exclude', '-x', action='append', default=[], help='Locales to exclude. Default is none. Can be used multiple times.')
    parser.add_argument('--use-fuzzy', '-f', dest='fuzzy', action='store_true', help='Use fuzzy translations.')
    parser.add_argument('--ignore', '-i', action='append', dest='ignore_patterns', default=[], metavar='PATTERN', help='Ignore directories matching this glob-style pattern. Use multiple times to ignore more.')
```

`django/django/core/management/commands/loaddata.py:51`

```python
def add_arguments(self, parser):
    parser.add_argument('args', metavar='fixture', nargs='+', help='Fixture labels.')
    parser.add_argument('--database', default=DEFAULT_DB_ALIAS, choices=tuple(connections), help='Nominates a specific database to load fixtures into. Defaults to the "default" database.')
    parser.add_argument('--app', dest='app_label', help='Only look for fixtures in the specified app.')
    parser.add_argument('--ignorenonexistent', '-i', action='store_true', dest='ignore', help='Ignores entries in the serialized data for fields that do not currently exist on the model.')
    parser.add_argument('-e', '--exclude', action='append', default=[], help='An app_label or app_label.ModelName to exclude. Can be used multiple times.')
    parser.add_argument('--format', help='Format of serialized data when reading from stdin.')
```

## ede35de2
verdict:

`django/django/contrib/postgres/indexes.py:227`

```python
def deconstruct(self):
    path, args, kwargs = super().deconstruct()
    if self.fillfactor is not None:
        kwargs['fillfactor'] = self.fillfactor
    return (path, args, kwargs)
```

`django/django/db/models/fields/__init__.py:2583`

```python
def deconstruct(self):
    name, path, args, kwargs = super().deconstruct()
    if self.db_collation:
        kwargs['db_collation'] = self.db_collation
    return (name, path, args, kwargs)
```

## 26fddbb9
verdict:

`django/django/core/management/commands/inspectdb.py:19`

```python
def add_arguments(self, parser):
    parser.add_argument('table', nargs='*', type=str, help='Selects what tables or views should be introspected.')
    parser.add_argument('--database', default=DEFAULT_DB_ALIAS, choices=tuple(connections), help='Nominates a database to introspect. Defaults to using the "default" database.')
    parser.add_argument('--include-partitions', action='store_true', help='Also output models for partition tables.')
    parser.add_argument('--include-views', action='store_true', help='Also output models for database views.')
```

`django/django/core/management/commands/sqlmigrate.py:12`

```python
def add_arguments(self, parser):
    parser.add_argument('app_label', help='App label of the application containing the migration.')
    parser.add_argument('migration_name', help='Migration name to print the SQL for.')
    parser.add_argument('--database', default=DEFAULT_DB_ALIAS, choices=tuple(connections), help='Nominates a database to create SQL for. Defaults to the "default" database.')
    parser.add_argument('--backwards', action='store_true', help='Creates SQL to unapply the migration, rather than to apply it')
```

## ab71c58c
verdict:

`django/django/forms/fields.py:394`

```python
def widget_attrs(self, widget):
    attrs = super().widget_attrs(widget)
    if isinstance(widget, NumberInput) and 'step' not in widget.attrs:
        if self.step_size is not None:
            step = str(self.step_size)
        else:
            step = 'any'
        attrs.setdefault('step', step)
    return attrs
```

`django/django/forms/fields.py:451`

```python
def widget_attrs(self, widget):
    attrs = super().widget_attrs(widget)
    if isinstance(widget, NumberInput) and 'step' not in widget.attrs:
        if self.decimal_places is not None:
            step = str(Decimal(1).scaleb(-self.decimal_places)).lower()
        else:
            step = 'any'
        attrs.setdefault('step', step)
    return attrs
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

## e2110135
verdict:

`django/django/db/migrations/operations/fields.py:174`

```python
def database_forwards(self, app_label, schema_editor, from_state, to_state):
    from_model = from_state.apps.get_model(app_label, self.model_name)
    if self.allow_migrate_model(schema_editor.connection.alias, from_model):
        schema_editor.remove_field(from_model, from_model._meta.get_field(self.name))
```

`django/django/db/migrations/operations/fields.py:316`

```python
def database_backwards(self, app_label, schema_editor, from_state, to_state):
    to_model = to_state.apps.get_model(app_label, self.model_name)
    if self.allow_migrate_model(schema_editor.connection.alias, to_model):
        from_model = from_state.apps.get_model(app_label, self.model_name)
        schema_editor.alter_field(from_model, from_model._meta.get_field(self.new_name), to_model._meta.get_field(self.old_name))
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

## bbd5377e
verdict:

`django/django/db/models/expressions.py:1205`

```python
def resolve_expression(self, query=None, allow_joins=True, reuse=None, summarize=False, for_save=False):
    c = super().resolve_expression(query, allow_joins, reuse, summarize, for_save)
    c.for_save = for_save
    return c
```

`django/django/db/models/expressions.py:1611`

```python
def resolve_expression(self, query=None, allow_joins=True, reuse=None, summarize=False, for_save=False):
    resolved = super().resolve_expression(query, allow_joins, reuse, summarize, for_save)
    if not getattr(resolved.expression, 'conditional', False):
        raise TypeError('Cannot negate non-conditional expressions.')
    return resolved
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

## 9ad25c9b
verdict:

`django/django/core/serializers/json.py:75`

```python
def _handle_object(self, obj):
    try:
        yield from super()._handle_object(obj)
    except (GeneratorExit, DeserializationError):
        raise
    except Exception as exc:
        raise DeserializationError(f'Error deserializing object: {exc}') from exc
```

`django/django/core/serializers/pyyaml.py:75`

```python
def _handle_object(self, obj):
    try:
        yield from super()._handle_object(obj)
    except (GeneratorExit, DeserializationError):
        raise
    except Exception as exc:
        raise DeserializationError(f'Error deserializing object: {exc}') from exc
```

## c5244c5e
verdict:

`django/django/contrib/admin/checks.py:883`

```python
def _check_inlines(self, obj):
    if not isinstance(obj.inlines, (list, tuple)):
        return must_be('a list or tuple', option='inlines', obj=obj, id='admin.E103')
    else:
        return list(chain.from_iterable((self._check_inlines_item(obj, item, 'inlines[%d]' % index) for index, item in enumerate(obj.inlines))))
```

`django/django/contrib/admin/checks.py:1027`

```python
def _check_list_filter(self, obj):
    if not isinstance(obj.list_filter, (list, tuple)):
        return must_be('a list or tuple', option='list_filter', obj=obj, id='admin.E112')
    else:
        return list(chain.from_iterable((self._check_list_filter_item(obj, item, 'list_filter[%d]' % index) for index, item in enumerate(obj.list_filter))))
```

## c878ed73
verdict:

`django/django/core/management/sql.py:22`

```python
def emit_pre_migrate_signal(verbosity, interactive, db, **kwargs):
    for app_config in apps.get_app_configs():
        if app_config.models_module is None:
            continue
        if verbosity >= 2:
            stdout = kwargs.get('stdout', sys.stdout)
            stdout.write('Running pre-migrate handlers for application %s' % app_config.label)
        models.signals.pre_migrate.send(sender=app_config, app_config=app_config, verbosity=verbosity, interactive=interactive, using=db, **kwargs)
```

`django/django/core/management/sql.py:42`

```python
def emit_post_migrate_signal(verbosity, interactive, db, **kwargs):
    for app_config in apps.get_app_configs():
        if app_config.models_module is None:
            continue
        if verbosity >= 2:
            stdout = kwargs.get('stdout', sys.stdout)
            stdout.write('Running post-migrate handlers for application %s' % app_config.label)
        models.signals.post_migrate.send(sender=app_config, app_config=app_config, verbosity=verbosity, interactive=interactive, using=db, **kwargs)
```

## c9ea8c61
verdict:

`django/django/contrib/admin/checks.py:196`

```python
def _check_autocomplete_fields(self, obj):
    if not isinstance(obj.autocomplete_fields, (list, tuple)):
        return must_be('a list or tuple', option='autocomplete_fields', obj=obj, id='admin.E036')
    else:
        return list(chain.from_iterable([self._check_autocomplete_fields_item(obj, field_name, 'autocomplete_fields[%d]' % index) for index, field_name in enumerate(obj.autocomplete_fields)]))
```

`django/django/contrib/admin/checks.py:936`

```python
def _check_list_display(self, obj):
    if not isinstance(obj.list_display, (list, tuple)):
        return must_be('a list or tuple', option='list_display', obj=obj, id='admin.E107')
    else:
        return list(chain.from_iterable((self._check_list_display_item(obj, item, 'list_display[%d]' % index) for index, item in enumerate(obj.list_display))))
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

## 5980d556
verdict:

`django/django/db/models/constraints.py:569`

```python
def deconstruct(self):
    path, args, kwargs = super().deconstruct()
    if self.fields:
        kwargs['fields'] = self.fields
    if self.condition:
        kwargs['condition'] = self.condition
    if self.deferrable:
        kwargs['deferrable'] = self.deferrable
    if self.include:
        kwargs['include'] = self.include
    if self.opclasses:
        kwargs['opclasses'] = self.opclasses
    if self.nulls_distinct is not None:
        kwargs['nulls_distinct'] = self.nulls_distinct
    return (path, self.expressions, kwargs)
```

`django/django/db/models/fields/related.py:408`

```python
def deconstruct(self):
    name, path, args, kwargs = super().deconstruct()
    if self._limit_choices_to:
        kwargs['limit_choices_to'] = self._limit_choices_to
    if self._related_name is not None:
        kwargs['related_name'] = self._related_name
    if self._related_query_name is not None:
        kwargs['related_query_name'] = self._related_query_name
    return (name, path, args, kwargs)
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

## 3d4712bb
verdict:

`django/django/core/files/uploadhandler.py:167`

```python
def new_file(self, *args, **kwargs):
    super().new_file(*args, **kwargs)
    self.file = TemporaryUploadedFile(self.file_name, self.content_type, 0, self.charset, self.content_type_extra)
```

`django/django/core/files/uploadhandler.py:225`

```python
def new_file(self, *args, **kwargs):
    super().new_file(*args, **kwargs)
    if self.activated:
        self.file = BytesIO()
        raise StopFutureHandlers()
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

## 6c266aa9
verdict:

`django/django/views/decorators/clickjacking.py:18`

```python
async def _view_wrapper(*args, **kwargs):
    response = await view_func(*args, **kwargs)
    if response.get('X-Frame-Options') is None:
        response['X-Frame-Options'] = 'DENY'
    return response
```

`django/django/views/decorators/clickjacking.py:48`

```python
async def _view_wrapper(*args, **kwargs):
    response = await view_func(*args, **kwargs)
    if response.get('X-Frame-Options') is None:
        response['X-Frame-Options'] = 'SAMEORIGIN'
    return response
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

## 3ecd6c9a
verdict:

`axiom-9a4f54a/axiom/cli.py:572`

```python
def _names_module(target: list[str], module: list[str], language: str) -> bool:
    n = len(module) if language != 'python' else len(target)
    n = min(n, len(target))
    return n > 0 and target[-n:] == module[-n:]
```

`axiom-9a4f54a/axiom/services/gnn_service.py:1006`

```python
def _module_match(file_segs: list[str], module: str) -> bool:
    m = module.split('.')
    k = min(len(m), len(file_segs), 2)
    return k > 0 and file_segs[-k:] == m[-k:]
```

## 426fd122
verdict:

`django/django/db/models/fields/__init__.py:2083`

```python
def formfield(self, **kwargs):
    return super().formfield(**{'path': self.path() if callable(self.path) else self.path, 'match': self.match, 'recursive': self.recursive, 'form_class': forms.FilePathField, 'allow_files': self.allow_files, 'allow_folders': self.allow_folders, **kwargs})
```

`django/django/db/models/fields/json.py:143`

```python
def formfield(self, **kwargs):
    return super().formfield(**{'form_class': forms.JSONField, 'encoder': self.encoder, 'decoder': self.decoder, **kwargs})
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

## 25bf4cf5
verdict:

`django/django/http/request.py:675`

```python
def __deepcopy__(self, memo):
    result = self.__class__('', mutable=True, encoding=self.encoding)
    memo[id(self)] = result
    for key, value in self.lists():
        result.setlist(copy.deepcopy(key, memo), copy.deepcopy(value, memo))
    return result
```

`django/django/utils/datastructures.py:100`

```python
def __deepcopy__(self, memo):
    result = self.__class__()
    memo[id(self)] = result
    for key, value in dict.items(self):
        dict.__setitem__(result, copy.deepcopy(key, memo), copy.deepcopy(value, memo))
    return result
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

## 3e48e25d
verdict:

`django/django/contrib/admin/helpers.py:481`

```python
def __init__(self, formset, form, fieldsets, prepopulated_fields, original, readonly_fields=None, model_admin=None, view_on_site_url=None):
    self.formset = formset
    self.model_admin = model_admin
    self.original = original
    self.show_url = original and view_on_site_url is not None
    self.absolute_url = view_on_site_url
    super().__init__(form, fieldsets, prepopulated_fields, readonly_fields, model_admin)
```

`django/django/contrib/admin/widgets.py:158`

```python
def __init__(self, rel, admin_site, attrs=None, using=None):
    self.rel = rel
    self.admin_site = admin_site
    self.db = using
    super().__init__(attrs)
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

## 6836309a
verdict:

`django/django/core/management/commands/listurls.py:35`

```python
def add_arguments(self, parser: CommandParser):
    super().add_arguments(parser)
    parser.add_argument('--unsorted', '-u', action='store_true', dest='unsorted', help='Show URLs without sorting them alphabetically.')
    parser.add_argument('--prefix', '-p', dest='prefixes', help='Only list URLs with these prefixes.', nargs='+')
    parser.add_argument('--format', '-f', choices=FORMATS, default='tabular', dest='format', help='Formatting style of the output')
```

`django/django/core/management/commands/squashmigrations.py:21`

```python
def add_arguments(self, parser):
    parser.add_argument('app_label', help='App label of the application to squash migrations for.')
    parser.add_argument('start_migration_name', nargs='?', help='Migrations will be squashed starting from and including this migration.')
    parser.add_argument('migration_name', help='Migrations will be squashed until and including this migration.')
    parser.add_argument('--no-optimize', action='store_true', help='Do not try to optimize the squashed operations.')
    parser.add_argument('--noinput', '--no-input', action='store_false', dest='interactive', help='Tells Django to NOT prompt the user for input of any kind.')
    parser.add_argument('--squashed-name', help='Sets the name of the new squashed migration.')
    parser.add_argument('--no-header', action='store_false', dest='include_header', help='Do not add a header comment to the new squashed migration.')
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

## f5d489e4
verdict:

`django/django/db/models/aggregates.py:65`

```python
def as_sql(self, compiler, connection, **extra_context):
    if not connection.features.supports_aggregate_order_by_clause:
        raise NotSupportedError('This database backend does not support specifying an order on aggregates.')
    return super().as_sql(compiler, connection, **extra_context)
```

`django/django/db/models/aggregates.py:232`

```python
def as_sql(self, compiler, connection, **extra_context):
    if not connection.features.supports_any_value:
        raise NotSupportedError('ANY_VALUE is not supported on this database backend.')
    return super().as_sql(compiler, connection, **extra_context)
```

## 87ae4be4
verdict:

`django/django/contrib/auth/models.py:281`

```python
async def _auser_has_perm(user, perm, obj):
    for backend in auth.get_backends():
        if not hasattr(backend, 'ahas_perm'):
            continue
        try:
            if await backend.ahas_perm(user, perm, obj):
                return True
        except PermissionDenied:
            return False
    return False
```

`django/django/contrib/auth/models.py:309`

```python
async def _auser_has_module_perms(user, app_label):
    for backend in auth.get_backends():
        if not hasattr(backend, 'ahas_module_perms'):
            continue
        try:
            if await backend.ahas_module_perms(user, app_label):
                return True
        except PermissionDenied:
            return False
    return False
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

## 247b0e14
verdict:

`click/src/click/_compat.py:287`

```python
def _force_correct_text_reader(text_reader: t.IO[t.Any], encoding: str | None, errors: str | None, force_readable: bool=False) -> t.TextIO:
    return _force_correct_text_stream(text_reader, encoding, errors, _is_binary_reader, _find_binary_reader, force_readable=force_readable)
```

`click/src/click/_compat.py:303`

```python
def _force_correct_text_writer(text_writer: t.IO[t.Any], encoding: str | None, errors: str | None, force_writable: bool=False) -> t.TextIO:
    return _force_correct_text_stream(text_writer, encoding, errors, _is_binary_writer, _find_binary_writer, force_writable=force_writable)
```

## 09c8ced5
verdict:

`django/django/db/models/fields/__init__.py:300`

```python
def check(self, **kwargs):
    return [*self._check_field_name(), *self._check_choices(), *self._check_db_default(**kwargs), *self._check_db_index(), *self._check_db_comment(**kwargs), *self._check_null_allowed_for_primary_keys(), *self._check_backend_specific_checks(**kwargs), *self._check_validators(), *self._check_deprecation_details()]
```

`django/django/db/models/fields/related.py:124`

```python
def check(self, **kwargs):
    return [*super().check(**kwargs), *self._check_related_name_is_valid(), *self._check_related_query_name_is_valid(), *self._check_relation_model_exists(), *self._check_referencing_to_swapped_model(), *self._check_clashes()]
```

## e323a75e
verdict:

`django/django/dispatch/dispatcher.py:324`

```python
async def asend():
    async_responses = []
    for receiver in async_receivers:
        try:
            response = await receiver(signal=self, sender=sender, **named)
        except Exception as err:
            self._log_robust_failure(receiver, err)
            async_responses.append((receiver, err))
        else:
            async_responses.append((receiver, response))
    return async_responses
```

`django/django/dispatch/dispatcher.py:377`

```python
def sync_send():
    responses = []
    for receiver in sync_receivers:
        try:
            response = receiver(signal=self, sender=sender, **named)
        except Exception as err:
            self._log_robust_failure(receiver, err)
            responses.append((receiver, err))
        else:
            responses.append((receiver, response))
    return responses
```

## 59bdc22c
verdict:

`django/django/template/base.py:171`

```python
def render(self, context):
    with context.render_context.push_state(self):
        if context.template is None:
            with context.bind_template(self):
                context.template_name = self.name
                return self._render(context)
        else:
            return self._render(context)
```

`django/django/template/base.py:357`

```python
def render(self, context):
    with context.render_context.push_state(self):
        if context.template is None:
            with context.bind_template(self):
                context.template_name = self.name
                return self._render(context)
        else:
            return self._render(context)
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

## 59a918a7
verdict:

`requests/src/requests/api.py:154`

```python
def patch(url: _t.UriType, data: _t.DataType=None, **kwargs: Unpack[_t.DataKwargs]) -> Response:
    return request('patch', url, data=data, **kwargs)
```

`requests/src/requests/sessions.py:695`

```python
def post(self, url: _t.UriType, data: _t.DataType=None, json: _t.JsonType=None, **kwargs: Unpack[_t.PostKwargs]) -> Response:
    return self.request('POST', url, data=data, json=json, **kwargs)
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

## 5156dc78
verdict:

`django/django/contrib/admin/options.py:2066`

```python
def changeform_view(self, request, object_id=None, form_url='', extra_context=None):
    if request.method in ('GET', 'HEAD', 'OPTIONS', 'QUERY', 'TRACE'):
        return self._changeform_view(request, object_id, form_url, extra_context)
    with transaction.atomic(using=router.db_for_write(self.model)):
        return self._changeform_view(request, object_id, form_url, extra_context)
```

`django/django/contrib/admin/options.py:2509`

```python
def delete_view(self, request, object_id, extra_context=None):
    if request.method in ('GET', 'HEAD', 'OPTIONS', 'QUERY', 'TRACE'):
        return self._delete_view(request, object_id, extra_context)
    with transaction.atomic(using=router.db_for_write(self.model)):
        return self._delete_view(request, object_id, extra_context)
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

## 991e38b7
verdict:

`django/django/contrib/admin/helpers.py:481`

```python
def __init__(self, formset, form, fieldsets, prepopulated_fields, original, readonly_fields=None, model_admin=None, view_on_site_url=None):
    self.formset = formset
    self.model_admin = model_admin
    self.original = original
    self.show_url = original and view_on_site_url is not None
    self.absolute_url = view_on_site_url
    super().__init__(form, fieldsets, prepopulated_fields, readonly_fields, model_admin)
```

`django/django/db/migrations/operations/special.py:77`

```python
def __init__(self, sql, reverse_sql=None, state_operations=None, hints=None, elidable=False):
    self.sql = sql
    self.reverse_sql = reverse_sql
    self.state_operations = state_operations or []
    self.hints = hints or {}
    self.elidable = elidable
```

## 15593771
verdict:

`django/django/db/models/fields/__init__.py:1748`

```python
def __init__(self, verbose_name=None, name=None, max_digits=None, decimal_places=None, **kwargs):
    self.max_digits, self.decimal_places = (max_digits, decimal_places)
    super().__init__(verbose_name, name, **kwargs)
```

`django/django/db/models/fields/files.py:425`

```python
def __init__(self, verbose_name=None, name=None, width_field=None, height_field=None, **kwargs):
    self.width_field, self.height_field = (width_field, height_field)
    super().__init__(verbose_name, name, **kwargs)
```

## 1e28ff7a
verdict:

`django/django/db/models/fields/json.py:323`

```python
def process_lhs(self, compiler, connection):
    lhs, lhs_params = super().process_lhs(compiler, connection)
    if connection.vendor == 'mysql':
        return ('LOWER(%s)' % lhs, lhs_params)
    return (lhs, lhs_params)
```

`django/django/db/models/fields/json.py:329`

```python
def process_rhs(self, compiler, connection):
    rhs, rhs_params = super().process_rhs(compiler, connection)
    if connection.vendor == 'mysql':
        return ('LOWER(%s)' % rhs, rhs_params)
    return (rhs, rhs_params)
```

## 9b90cb87
verdict:

`requests/src/requests/api.py:137`

```python
def put(url: _t.UriType, data: _t.DataType=None, **kwargs: Unpack[_t.DataKwargs]) -> Response:
    return request('put', url, data=data, **kwargs)
```

`requests/src/requests/sessions.py:728`

```python
def patch(self, url: _t.UriType, data: _t.DataType=None, **kwargs: Unpack[_t.DataKwargs]) -> Response:
    return self.request('PATCH', url, data=data, **kwargs)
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

## 9e001a56
verdict:

`django/django/views/debug.py:448`

```python
def get_traceback_html(self):
    with self.html_template_path.open(encoding='utf-8') as fh:
        t = DEBUG_ENGINE.from_string(fh.read())
    c = Context(self.get_traceback_data(), use_l10n=False)
    return t.render(c)
```

`django/django/views/debug.py:695`

```python
def default_urlconf(request):
    with builtin_template_path('default_urlconf.html').open(encoding='utf-8') as fh:
        t = DEBUG_ENGINE.from_string(fh.read())
    c = Context({'version': get_docs_version()})
    return HttpResponse(t.render(c))
```

## 26dfa515
verdict:

`django/django/contrib/gis/db/models/fields.py:449`

```python
def deconstruct(self):
    name, path, args, kwargs = super().deconstruct()
    if self.editable:
        kwargs['editable'] = True
    else:
        del kwargs['editable']
    return (name, path, args, kwargs)
```

`django/django/db/models/fields/__init__.py:2766`

```python
def deconstruct(self):
    name, path, args, kwargs = super().deconstruct()
    if self.editable:
        kwargs['editable'] = True
    else:
        del kwargs['editable']
    return (name, path, args, kwargs)
```

## f88fe0cb
verdict:

`django/django/views/debug.py:455`

```python
def get_traceback_text(self):
    with self.text_template_path.open(encoding='utf-8') as fh:
        t = DEBUG_ENGINE.from_string(fh.read())
    c = Context(self.get_traceback_data(), autoescape=False, use_l10n=False)
    return t.render(c)
```

`django/django/views/debug.py:695`

```python
def default_urlconf(request):
    with builtin_template_path('default_urlconf.html').open(encoding='utf-8') as fh:
        t = DEBUG_ENGINE.from_string(fh.read())
    c = Context({'version': get_docs_version()})
    return HttpResponse(t.render(c))
```

## 0a07c541
verdict:

`django/django/db/backends/base/creation.py:217`

```python
def _create_test_db(self, verbosity, autoclobber, keepdb=False):
    test_database_name = self._get_test_db_name()
    test_db_params = {'dbname': self.connection.ops.quote_name(test_database_name), 'suffix': self.sql_table_creation_suffix()}
    with self._nodb_cursor() as cursor:
        try:
            self._execute_create_test_db(cursor, test_db_params, keepdb)
        except Exception as e:
            if keepdb:
                return test_database_name
            self.log('Got an error creating the test database: %s' % e)
            if not autoclobber:
                confirm = input("Type 'yes' if you would like to try deleting the test database '%s', or 'no' to cancel: " % test_database_name)
            if autoclobber or confirm == 'yes':
                try:
                    if verbosity >= 1:
                        self.log('Destroying old test database for alias %s...' % (self._get_database_display_str(verbosity, test_database_name),))
                    cursor.execute('DROP DATABASE %(dbname)s' % test_db_params)
                    self._execute_create_test_db(cursor, test_db_params, keepdb)
                except Exception as e:
                    self.log('Got an error recreating the test database: %s' % e)
                    sys.exit(2)
            else:
                self.log('Tests cancelled.')
                sys.exit(1)
    return test_database_name
```

`django/django/db/backends/mysql/creation.py:31`

```python
def _clone_test_db(self, suffix, verbosity, keepdb=False):
    source_database_name = self.connection.settings_dict['NAME']
    target_database_name = self.get_test_db_clone_settings(suffix)['NAME']
    test_db_params = {'dbname': self.connection.ops.quote_name(target_database_name), 'suffix': self.sql_table_creation_suffix()}
    with self._nodb_cursor() as cursor:
        try:
            self._execute_create_test_db(cursor, test_db_params, keepdb)
        except Exception:
            if keepdb:
                return
            try:
                if verbosity >= 1:
                    self.log('Destroying old test database for alias %s...' % (self._get_database_display_str(verbosity, target_database_name),))
                cursor.execute('DROP DATABASE %(dbname)s' % test_db_params)
                self._execute_create_test_db(cursor, test_db_params, keepdb)
            except Exception as e:
                self.log('Got an error recreating the test database: %s' % e)
                sys.exit(2)
    self._clone_db(source_database_name, target_database_name)
```

## fc5eb52f
verdict:

`django/django/contrib/admin/checks.py:509`

```python
def _check_form(self, obj):
    if not _issubclass(obj.form, BaseModelForm):
        return must_inherit_from(parent='BaseModelForm', option='form', obj=obj, id='admin.E016')
    else:
        return []
```

`django/django/contrib/admin/checks.py:1368`

```python
def _check_formset(self, obj):
    if not _issubclass(obj.formset, BaseModelFormSet):
        return must_inherit_from(parent='BaseModelFormSet', option='formset', obj=obj, id='admin.E206')
    else:
        return []
```

## bdaef59d
verdict:

`django/django/contrib/admin/checks.py:1340`

```python
def _check_extra(self, obj):
    if not isinstance(obj.extra, int):
        return must_be('an integer', option='extra', obj=obj, id='admin.E203')
    else:
        return []
```

`django/django/contrib/admin/checks.py:1368`

```python
def _check_formset(self, obj):
    if not _issubclass(obj.formset, BaseModelFormSet):
        return must_inherit_from(parent='BaseModelFormSet', option='formset', obj=obj, id='admin.E206')
    else:
        return []
```

## 5becedd1
verdict:

`django/django/contrib/gis/forms/widgets.py:105`

```python
def deserialize(self, value):
    geom = super().deserialize(value)
    if geom and json_regex.match(value) and (self.map_srid != 4326):
        geom.srid = self.map_srid
    return geom
```

`django/django/forms/fields.py:767`

```python
def widget_attrs(self, widget):
    attrs = super().widget_attrs(widget)
    if isinstance(widget, FileInput) and 'accept' not in widget.attrs:
        attrs.setdefault('accept', 'image/*')
    return attrs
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

## fdb99541
verdict:

`django/django/contrib/gis/gdal/prototypes/errcheck.py:76`

```python
def check_geom(result, func, cargs):
    if isinstance(result, int):
        result = c_void_p(result)
    if not result:
        raise GDALException('Invalid geometry pointer returned from "%s".' % func.__name__)
    return result
```

`django/django/contrib/gis/gdal/prototypes/errcheck.py:124`

```python
def check_pointer(result, func, cargs):
    if isinstance(result, int):
        result = c_void_p(result)
    if result:
        return result
    else:
        raise GDALException('Invalid pointer returned from "%s"' % func.__name__)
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

## b74ee384
verdict:

`django/django/db/migrations/executor.py:16`

```python
def __init__(self, connection, progress_callback=None):
    self.connection = connection
    self.loader = MigrationLoader(self.connection)
    self.recorder = MigrationRecorder(self.connection)
    self.progress_callback = progress_callback
```

`django/django/views/debug.py:322`

```python
def __init__(self, request, exc_type, exc_value, tb, is_email=False):
    self.request = request
    self.filter = get_exception_reporter_filter(self.request)
    self.exc_type = exc_type
    self.exc_value = exc_value
    self.tb = tb
    self.is_email = is_email
    self.template_info = getattr(self.exc_value, 'template_debug', None)
    self.template_does_not_exist = False
    self.postmortem = None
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

## 6b00fff5
verdict:

`django/django/db/models/constraints.py:470`

```python
def constraint_sql(self, model, schema_editor):
    fields = [model._meta.get_field(field_name) for field_name in self.fields]
    include = [model._meta.get_field(field_name).column for field_name in self.include]
    condition = self._get_condition_sql(model, schema_editor)
    expressions = self._get_index_expressions(model, schema_editor)
    return schema_editor._unique_sql(model, fields, self.name, condition=condition, deferrable=self.deferrable, include=include, opclasses=self.opclasses, expressions=expressions, nulls_distinct=self.nulls_distinct)
```

`django/django/db/models/constraints.py:489`

```python
def create_sql(self, model, schema_editor):
    fields = [model._meta.get_field(field_name) for field_name in self.fields]
    include = [model._meta.get_field(field_name).column for field_name in self.include]
    condition = self._get_condition_sql(model, schema_editor)
    expressions = self._get_index_expressions(model, schema_editor)
    return schema_editor._create_unique_sql(model, fields, self.name, condition=condition, deferrable=self.deferrable, include=include, opclasses=self.opclasses, expressions=expressions, nulls_distinct=self.nulls_distinct)
```

## f0ba48ae
verdict:

`django/django/contrib/contenttypes/fields.py:505`

```python
def get_reverse_path_info(self, filtered_relation=None):
    opts = self.model._meta
    from_opts = self.remote_field.model._meta
    return [PathInfo(from_opts=from_opts, to_opts=opts, target_fields=(opts.pk,), join_field=self, m2m=False, direct=False, filtered_relation=filtered_relation)]
```

`django/django/db/models/fields/related.py:910`

```python
def get_reverse_path_info(self, filtered_relation=None):
    opts = self.model._meta
    from_opts = self.remote_field.model._meta
    return [PathInfo(from_opts=from_opts, to_opts=opts, target_fields=(opts.pk,), join_field=self.remote_field, m2m=not self.unique, direct=False, filtered_relation=filtered_relation)]
```

## c0f9f009
verdict:

`django/django/core/management/commands/makemigrations.py:30`

```python
def add_arguments(self, parser):
    parser.add_argument('args', metavar='app_label', nargs='*', help='Specify the app label(s) to create migrations for.')
    parser.add_argument('--dry-run', action='store_true', help="Just show what migrations would be made; don't actually write them.")
    parser.add_argument('--merge', action='store_true', help='Enable fixing of migration conflicts.')
    parser.add_argument('--empty', action='store_true', help='Create an empty migration.')
    parser.add_argument('--noinput', '--no-input', action='store_false', dest='interactive', help='Tells Django to NOT prompt the user for input of any kind.')
    parser.add_argument('-n', '--name', help='Use this name for migration file(s).')
    parser.add_argument('--no-header', action='store_false', dest='include_header', help='Do not add header comments to new migration file(s).')
    parser.add_argument('--check', action='store_true', dest='check_changes', help="Exit with a non-zero status if model changes are missing migrations and don't actually write them. Implies --dry-run.")
    parser.add_argument('--scriptable', action='store_true', dest='scriptable', help='Divert log output and input prompts to stderr, writing only paths of generated migration files to stdout.')
    parser.add_argument('--update', action='store_true', dest='update', help='Merge model changes into the latest migration and optimize the resulting operations.')
```

`django/django/core/management/commands/squashmigrations.py:21`

```python
def add_arguments(self, parser):
    parser.add_argument('app_label', help='App label of the application to squash migrations for.')
    parser.add_argument('start_migration_name', nargs='?', help='Migrations will be squashed starting from and including this migration.')
    parser.add_argument('migration_name', help='Migrations will be squashed until and including this migration.')
    parser.add_argument('--no-optimize', action='store_true', help='Do not try to optimize the squashed operations.')
    parser.add_argument('--noinput', '--no-input', action='store_false', dest='interactive', help='Tells Django to NOT prompt the user for input of any kind.')
    parser.add_argument('--squashed-name', help='Sets the name of the new squashed migration.')
    parser.add_argument('--no-header', action='store_false', dest='include_header', help='Do not add a header comment to the new squashed migration.')
```

## 80d6952f
verdict:

`django/django/contrib/admin/checks.py:276`

```python
def _check_raw_id_fields(self, obj):
    if not isinstance(obj.raw_id_fields, (list, tuple)):
        return must_be('a list or tuple', option='raw_id_fields', obj=obj, id='admin.E001')
    else:
        return list(chain.from_iterable((self._check_raw_id_fields_item(obj, field_name, 'raw_id_fields[%d]' % index) for index, field_name in enumerate(obj.raw_id_fields))))
```

`django/django/contrib/admin/checks.py:518`

```python
def _check_filter_vertical(self, obj):
    if not isinstance(obj.filter_vertical, (list, tuple)):
        return must_be('a list or tuple', option='filter_vertical', obj=obj, id='admin.E017')
    else:
        return list(chain.from_iterable((self._check_filter_item(obj, field_name, 'filter_vertical[%d]' % index) for index, field_name in enumerate(obj.filter_vertical))))
```

## b948b12f
verdict:

`django/django/core/serializers/python.py:95`

```python
def queryset_iterator(obj, field):
    query_set = getattr(obj, field.name).select_related(None).only('pk')
    if not query_set.totally_ordered:
        current_ordering = query_set.query.order_by or query_set.model._meta.ordering or []
        query_set = query_set.order_by(*current_ordering, 'pk')
    chunk_size = 2000 if query_set._prefetch_related_lookups else None
    return query_set.iterator(chunk_size=chunk_size)
```

`django/django/core/serializers/xml_serializer.py:191`

```python
def queryset_iterator(obj, field):
    query_set = getattr(obj, field.name).select_related(None).only('pk')
    if not query_set.totally_ordered:
        current_ordering = query_set.query.order_by or query_set.model._meta.ordering or []
        query_set = query_set.order_by(*current_ordering, 'pk')
    chunk_size = 2000 if query_set._prefetch_related_lookups else None
    return query_set.iterator(chunk_size=chunk_size)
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

## 37ce9052
verdict:

`requests/src/requests/sessions.py:655`

```python
def get(self, url: _t.UriType, params: _t.ParamsType=None, **kwargs: Unpack[_t.GetKwargs]) -> Response:
    kwargs.setdefault('allow_redirects', True)
    return self.request('GET', url, params=params, **kwargs)
```

`requests/src/requests/sessions.py:684`

```python
def head(self, url: _t.UriType, **kwargs: Unpack[_t.RequestKwargs]) -> Response:
    kwargs.setdefault('allow_redirects', False)
    return self.request('HEAD', url, **kwargs)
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

## 63937556
verdict:

`django/django/contrib/gis/db/models/functions.py:166`

```python
def as_sql(self, compiler, connection, **extra_context):
    if not connection.features.supports_area_geodetic and self.geo_field.geodetic(connection):
        raise NotSupportedError('Area on geodetic coordinate systems not supported.')
    return super().as_sql(compiler, connection, **extra_context)
```

`django/django/db/models/functions/json.py:69`

```python
def as_sql(self, compiler, connection, **extra_context):
    if not connection.features.has_json_object_function:
        raise NotSupportedError('JSONObject() is not supported on this database backend.')
    return super().as_sql(compiler, connection, **extra_context)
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

## b1211963
verdict:

`click/src/click/core.py:2632`

```python
def get_default(self, ctx: Context, call: bool=True) -> t.Any | t.Callable[[], t.Any] | None:
    value = ctx.lookup_default(self.name, call=False)
    if value is None and (not ctx._default_map_has(self.name)):
        value = self.default
    if call and callable(value):
        value = value()
    return value
```

`click/src/click/core.py:3372`

```python
def get_default(self, ctx: Context, call: bool=True) -> t.Any | t.Callable[[], t.Any] | None:
    raw = super().get_default(ctx, call=False)
    value = self._resolve_lazy_default(raw)
    if value is raw and call and callable(value):
        value = value()
    return value
```

## dda7dbda
verdict:

`django/django/contrib/auth/password_validation.py:79`

```python
def password_validators_help_texts(password_validators=None):
    help_texts = []
    if password_validators is None:
        password_validators = get_default_password_validators()
    for validator in password_validators:
        help_texts.append(validator.get_help_text())
    return help_texts
```

`django/django/core/checks/database.py:7`

```python
def check_database_backends(databases=None, **kwargs):
    if databases is None:
        return []
    issues = []
    for alias in databases:
        conn = connections[alias]
        issues.extend(conn.validation.check(**kwargs))
    return issues
```

## 5728e54d
verdict:

`django/django/contrib/postgres/indexes.py:127`

```python
def deconstruct(self):
    path, args, kwargs = super().deconstruct()
    if self.fillfactor is not None:
        kwargs['fillfactor'] = self.fillfactor
    if self.deduplicate_items is not None:
        kwargs['deduplicate_items'] = self.deduplicate_items
    return (path, args, kwargs)
```

`django/django/contrib/postgres/indexes.py:183`

```python
def deconstruct(self):
    path, args, kwargs = super().deconstruct()
    if self.buffering is not None:
        kwargs['buffering'] = self.buffering
    if self.fillfactor is not None:
        kwargs['fillfactor'] = self.fillfactor
    return (path, args, kwargs)
```

## c113d3e4
verdict:

`django/django/shortcuts.py:81`

```python
def get_object_or_404(klass, *args, **kwargs):
    queryset = _get_queryset(klass)
    if not hasattr(queryset, 'get'):
        klass__name = klass.__name__ if isinstance(klass, type) else klass.__class__.__name__
        raise ValueError("First argument to get_object_or_404() must be a Model, Manager, or QuerySet, not '%s'." % klass__name)
    try:
        return queryset.get(*args, **kwargs)
    except queryset.model.DoesNotExist:
        raise Http404(_('No %s matches the given query.') % queryset.model._meta.object_name)
```

`django/django/shortcuts.py:112`

```python
async def aget_object_or_404(klass, *args, **kwargs):
    queryset = _get_queryset(klass)
    if not hasattr(queryset, 'aget'):
        klass__name = klass.__name__ if isinstance(klass, type) else klass.__class__.__name__
        raise ValueError(f"First argument to aget_object_or_404() must be a Model, Manager, or QuerySet, not '{klass__name}'.")
    try:
        return await queryset.aget(*args, **kwargs)
    except queryset.model.DoesNotExist:
        raise Http404(_('No %s matches the given query.') % queryset.model._meta.object_name)
```

## a7927925
verdict:

`django/django/contrib/gis/gdal/geometries.py:464`

```python
def transform(self, coord_trans, clone=False):
    if clone:
        klone = self.clone()
        klone.transform(coord_trans)
        return klone
    if isinstance(coord_trans, CoordTransform):
        capi.geom_transform(self.ptr, coord_trans.ptr)
    elif isinstance(coord_trans, SpatialReference):
        capi.geom_transform_to(self.ptr, coord_trans.ptr)
    elif isinstance(coord_trans, (int, str)):
        sr = SpatialReference(coord_trans)
        capi.geom_transform_to(self.ptr, sr.ptr)
    else:
        raise TypeError('Transform only accepts CoordTransform, SpatialReference, string, and integer objects.')
```

`django/django/contrib/gis/gdal/geometries.py:780`

```python
def add(self, geom):
    if isinstance(geom, OGRGeometry):
        if isinstance(geom, self.__class__):
            for g in geom:
                capi.add_geom(self.ptr, g.ptr)
        else:
            capi.add_geom(self.ptr, geom.ptr)
    elif isinstance(geom, str):
        tmp = OGRGeometry(geom)
        capi.add_geom(self.ptr, tmp.ptr)
    else:
        raise GDALException('Must add an OGRGeometry.')
```

## fe186232
verdict:

`django/django/contrib/admin/checks.py:363`

```python
def _check_fieldsets(self, obj):
    if obj.fieldsets is None:
        return []
    elif not isinstance(obj.fieldsets, (list, tuple)):
        return must_be('a list or tuple', option='fieldsets', obj=obj, id='admin.E007')
    else:
        seen_fields = []
        return list(chain.from_iterable((self._check_fieldsets_item(obj, fieldset, 'fieldsets[%d]' % index, seen_fields) for index, fieldset in enumerate(obj.fieldsets))))
```

`django/django/contrib/admin/checks.py:781`

```python
def _check_readonly_fields(self, obj):
    if obj.readonly_fields == ():
        return []
    elif not isinstance(obj.readonly_fields, (list, tuple)):
        return must_be('a list or tuple', option='readonly_fields', obj=obj, id='admin.E034')
    else:
        return list(chain.from_iterable((self._check_readonly_fields_item(obj, field_name, 'readonly_fields[%d]' % index) for index, field_name in enumerate(obj.readonly_fields))))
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

## f7d31aaf
verdict:

`django/django/db/migrations/operations/fields.py:181`

```python
def database_backwards(self, app_label, schema_editor, from_state, to_state):
    to_model = to_state.apps.get_model(app_label, self.model_name)
    if self.allow_migrate_model(schema_editor.connection.alias, to_model):
        from_model = from_state.apps.get_model(app_label, self.model_name)
        schema_editor.add_field(from_model, to_model._meta.get_field(self.name))
```

`django/django/db/migrations/operations/fields.py:306`

```python
def database_forwards(self, app_label, schema_editor, from_state, to_state):
    to_model = to_state.apps.get_model(app_label, self.model_name)
    if self.allow_migrate_model(schema_editor.connection.alias, to_model):
        from_model = from_state.apps.get_model(app_label, self.model_name)
        schema_editor.alter_field(from_model, from_model._meta.get_field(self.old_name), to_model._meta.get_field(self.new_name))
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

## 9be0ca3c
verdict:

`django/django/core/management/commands/sendtestemail.py:15`

```python
def add_arguments(self, parser):
    parser.add_argument('email', nargs='*', help='One or more email addresses to send a test email to.')
    parser.add_argument('--managers', action='store_true', help='Send a test email to the addresses specified in settings.MANAGERS.')
    parser.add_argument('--admins', action='store_true', help='Send a test email to the addresses specified in settings.ADMINS.')
    parser.add_argument('--using', default=None, help="Specify the MAILERS alias to use for sending the test email. Defaults to 'default'.")
```

`django/django/core/management/commands/shell.py:26`

```python
def add_arguments(self, parser):
    parser.add_argument('--no-startup', action='store_true', help='When using plain Python, ignore the PYTHONSTARTUP environment variable and ~/.pythonrc.py script.')
    parser.add_argument('--no-imports', action='store_true', help='Disable automatic imports of models.')
    parser.add_argument('-i', '--interface', choices=self.shells, help='Specify an interactive interpreter interface. Available options: "ipython", "bpython", and "python"')
    parser.add_argument('-c', '--command', help='Instead of opening an interactive shell, run a command as Django and exit.')
```

## c78562f7
verdict:

`django/django/db/models/base.py:2211`

```python
def _check_indexes(cls, databases):
    errors = []
    for db in databases:
        if not router.allow_migrate_model(db, cls):
            continue
        connection = connections[db]
        for index in cls._meta.indexes:
            errors.extend(index.check(cls, connection))
    return errors
```

`django/django/db/models/base.py:2536`

```python
def _check_constraints(cls, databases):
    errors = []
    for db in databases:
        if not router.allow_migrate_model(db, cls):
            continue
        connection = connections[db]
        for constraint in cls._meta.constraints:
            errors.extend(constraint.check(cls, connection))
    return errors
```

## e2eebbbf
verdict:

`django/django/contrib/postgres/indexes.py:100`

```python
def deconstruct(self):
    path, args, kwargs = super().deconstruct()
    if self.autosummarize is not None:
        kwargs['autosummarize'] = self.autosummarize
    if self.pages_per_range is not None:
        kwargs['pages_per_range'] = self.pages_per_range
    return (path, args, kwargs)
```

`django/django/db/models/fields/related.py:408`

```python
def deconstruct(self):
    name, path, args, kwargs = super().deconstruct()
    if self._limit_choices_to:
        kwargs['limit_choices_to'] = self._limit_choices_to
    if self._related_name is not None:
        kwargs['related_name'] = self._related_name
    if self._related_query_name is not None:
        kwargs['related_query_name'] = self._related_query_name
    return (name, path, args, kwargs)
```

## f4e2e1a3
verdict:

`django/django/contrib/contenttypes/fields.py:830`

```python
def create(self, **kwargs):
    self._remove_prefetched_objects()
    kwargs[self.content_type_field_name] = self.content_type
    kwargs[self.object_id_field_name] = self.pk_val
    db = router.db_for_write(self.model, instance=self.instance)
    return super().using(db).create(**kwargs)
```

`django/django/db/models/fields/related_descriptors.py:898`

```python
def create(self, **kwargs):
    self._check_fk_val()
    self._remove_prefetched_objects()
    kwargs[self.field.name] = self.instance
    db = router.db_for_write(self.model, instance=self.instance)
    return super(RelatedManager, self.db_manager(db)).create(**kwargs)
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

## 1b27551c
verdict:

`django/django/contrib/auth/middleware.py:250`

```python
def _remove_invalid_user(self, request):
    try:
        stored_backend = load_backend(request.session.get(auth.BACKEND_SESSION_KEY, ''))
    except ImportError:
        auth.logout(request)
    else:
        if isinstance(stored_backend, RemoteUserBackend):
            auth.logout(request)
```

`django/django/contrib/auth/middleware.py:266`

```python
async def _aremove_invalid_user(self, request):
    try:
        stored_backend = load_backend(await request.session.aget(auth.BACKEND_SESSION_KEY, ''))
    except ImportError:
        await auth.alogout(request)
    else:
        if isinstance(stored_backend, RemoteUserBackend):
            await auth.alogout(request)
```

## edf0d8ea
verdict:

`django/django/core/management/commands/loaddata.py:51`

```python
def add_arguments(self, parser):
    parser.add_argument('args', metavar='fixture', nargs='+', help='Fixture labels.')
    parser.add_argument('--database', default=DEFAULT_DB_ALIAS, choices=tuple(connections), help='Nominates a specific database to load fixtures into. Defaults to the "default" database.')
    parser.add_argument('--app', dest='app_label', help='Only look for fixtures in the specified app.')
    parser.add_argument('--ignorenonexistent', '-i', action='store_true', dest='ignore', help='Ignores entries in the serialized data for fields that do not currently exist on the model.')
    parser.add_argument('-e', '--exclude', action='append', default=[], help='An app_label or app_label.ModelName to exclude. Can be used multiple times.')
    parser.add_argument('--format', help='Format of serialized data when reading from stdin.')
```

`django/django/core/management/templates.py:47`

```python
def add_arguments(self, parser):
    parser.add_argument('name', help='Name of the application or project.')
    parser.add_argument('directory', nargs='?', help='Optional destination directory, this will be created if needed.')
    parser.add_argument('--template', help='The path or URL to load the template from.')
    parser.add_argument('--extension', '-e', dest='extensions', action='append', default=['py'], help='The file extension(s) to render (default: "py"). Separate multiple extensions with commas, or use -e multiple times.')
    parser.add_argument('--name', '-n', dest='files', action='append', default=[], help='The file name(s) to render. Separate multiple file names with commas, or use -n multiple times.')
    parser.add_argument('--exclude', '-x', action='append', default=argparse.SUPPRESS, nargs='?', const='', help='The directory name(s) to exclude, in addition to .git and __pycache__. Can be used multiple times.')
```

## 791f81c8
verdict:

`django/django/core/files/uploadedfile.py:30`

```python
def __init__(self, file=None, name=None, content_type=None, size=None, charset=None, content_type_extra=None):
    super().__init__(file, name)
    self.size = size
    self.content_type = content_type
    self.charset = charset
    self.content_type_extra = content_type_extra
```

`django/django/template/exceptions.py:28`

```python
def __init__(self, msg, tried=None, backend=None, chain=None):
    self.backend = backend
    if tried is None:
        tried = []
    self.tried = tried
    if chain is None:
        chain = []
    self.chain = chain
    super().__init__(msg)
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

## 87cfbb0b
verdict:

`django/django/contrib/postgres/forms/array.py:104`

```python
def has_changed(self, initial, data):
    try:
        value = self.to_python(data)
    except ValidationError:
        pass
    else:
        if initial in self.empty_values and value in self.empty_values:
            return False
    return super().has_changed(initial, data)
```

`django/django/contrib/postgres/forms/array.py:241`

```python
def has_changed(self, initial, data):
    try:
        data = self.to_python(data)
    except ValidationError:
        pass
    else:
        data, _ = self._remove_trailing_nulls(data)
        if initial in self.empty_values and data in self.empty_values:
            return False
    return super().has_changed(initial, data)
```

## a8b22002
verdict:

`django/django/contrib/admin/checks.py:1099`

```python
def _check_list_select_related(self, obj):
    if not isinstance(obj.list_select_related, (bool, list, tuple)):
        return must_be('a boolean, tuple or list', option='list_select_related', obj=obj, id='admin.E117')
    else:
        return []
```

`django/django/contrib/admin/checks.py:1207`

```python
def _check_search_fields(self, obj):
    if not isinstance(obj.search_fields, (list, tuple)):
        return must_be('a list or tuple', option='search_fields', obj=obj, id='admin.E126')
    else:
        return []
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

## b628a681
verdict:

`django/django/contrib/postgres/indexes.py:127`

```python
def deconstruct(self):
    path, args, kwargs = super().deconstruct()
    if self.fillfactor is not None:
        kwargs['fillfactor'] = self.fillfactor
    if self.deduplicate_items is not None:
        kwargs['deduplicate_items'] = self.deduplicate_items
    return (path, args, kwargs)
```

`django/django/db/models/fields/__init__.py:2640`

```python
def deconstruct(self):
    name, path, args, kwargs = super().deconstruct()
    if self.auto_now is not False:
        kwargs['auto_now'] = self.auto_now
    if self.auto_now_add is not False:
        kwargs['auto_now_add'] = self.auto_now_add
    if self.auto_now or self.auto_now_add:
        del kwargs['blank']
        del kwargs['editable']
    return (name, path, args, kwargs)
```

## 2e6acb2e
verdict:

`django/django/db/migrations/operations/fields.py:181`

```python
def database_backwards(self, app_label, schema_editor, from_state, to_state):
    to_model = to_state.apps.get_model(app_label, self.model_name)
    if self.allow_migrate_model(schema_editor.connection.alias, to_model):
        from_model = from_state.apps.get_model(app_label, self.model_name)
        schema_editor.add_field(from_model, to_model._meta.get_field(self.name))
```

`django/django/db/migrations/operations/models.py:615`

```python
def database_forwards(self, app_label, schema_editor, from_state, to_state):
    new_model = to_state.apps.get_model(app_label, self.name)
    if self.allow_migrate_model(schema_editor.connection.alias, new_model):
        old_model = from_state.apps.get_model(app_label, self.name)
        schema_editor.alter_db_table_comment(new_model, old_model._meta.db_table_comment, new_model._meta.db_table_comment)
```

## 1a3e6d2d
verdict:

`django/django/db/models/expressions.py:729`

```python
def __init__(self, lhs, connector, rhs, output_field=None):
    super().__init__(output_field=output_field)
    self.connector = connector
    self.lhs = lhs
    self.rhs = rhs
```

`django/django/template/loader_tags.py:166`

```python
def __init__(self, template, *args, extra_context=None, isolated_context=False, **kwargs):
    self.template = template
    self.extra_context = extra_context or {}
    self.isolated_context = isolated_context
    super().__init__(*args, **kwargs)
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

## 87fa44cc
verdict:

`django/django/contrib/sessions/backends/cached_db.py:34`

```python
def load(self):
    try:
        data = self._cache.get(self.cache_key)
    except Exception:
        data = None
    if data is None:
        s = self._get_session_from_db()
        if s:
            data = self.decode(s.session_data)
            self._cache.set(self.cache_key, data, self.get_expiry_age(expiry=s.expire_date))
        else:
            data = {}
    return data
```

`django/django/contrib/sessions/backends/cached_db.py:53`

```python
async def aload(self):
    try:
        data = await self._cache.aget(await self.acache_key())
    except Exception:
        data = None
    if data is None:
        s = await self._aget_session_from_db()
        if s:
            data = self.decode(s.session_data)
            await self._cache.aset(await self.acache_key(), data, await self.aget_expiry_age(expiry=s.expire_date))
        else:
            data = {}
    return data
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

## d49edb4e
verdict:

`django/django/core/cache/backends/base.py:335`

```python
async def aset_many(self, data, timeout=DEFAULT_TIMEOUT, version=None):
    if self.set_many.__func__ is not BaseCache.set_many:
        return await sync_to_async(self.set_many, thread_sensitive=True)(data, timeout=timeout, version=version)
    for key, value in data.items():
        await self.aset(key, value, timeout=timeout, version=version)
    return []
```

`django/django/core/cache/backends/base.py:353`

```python
async def adelete_many(self, keys, version=None):
    if self.delete_many.__func__ is not BaseCache.delete_many:
        return await sync_to_async(self.delete_many, thread_sensitive=True)(keys, version=version)
    for key in keys:
        await self.adelete(key, version=version)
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

## 5b043abe
verdict:

`django/django/db/migrations/operations/models.py:963`

```python
def database_forwards(self, app_label, schema_editor, from_state, to_state):
    model = from_state.apps.get_model(app_label, self.model_name)
    if self.allow_migrate_model(schema_editor.connection.alias, model):
        from_model_state = from_state.models[app_label, self.model_name_lower]
        index = from_model_state.get_index_by_name(self.name)
        schema_editor.remove_index(model, index)
```

`django/django/db/migrations/operations/models.py:1211`

```python
def database_forwards(self, app_label, schema_editor, from_state, to_state):
    model = to_state.apps.get_model(app_label, self.model_name)
    if self.allow_migrate_model(schema_editor.connection.alias, model):
        from_model_state = from_state.models[app_label, self.model_name_lower]
        constraint = from_model_state.get_constraint_by_name(self.name)
        schema_editor.remove_constraint(model, constraint)
```

## 8f229387
verdict:

`django/django/contrib/staticfiles/finders.py:194`

```python
def find(self, path, find_all=False):
    matches = []
    for app in self.apps:
        app_location = self.storages[app].location
        if app_location not in searched_locations:
            searched_locations.append(app_location)
        match = self.find_in_app(app, path)
        if match:
            if not find_all:
                return match
            matches.append(match)
    return matches
```

`django/django/template/base.py:1215`

```python
def get_nodes_by_type(self, nodetype):
    nodes = []
    if isinstance(self, nodetype):
        nodes.append(self)
    for attr in self.child_nodelists:
        nodelist = getattr(self, attr, None)
        if nodelist:
            nodes.extend(nodelist.get_nodes_by_type(nodetype))
    return nodes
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

## 5716157d
verdict:

`django/django/core/files/storage/memory.py:171`

```python
def __init__(self, location=None, base_url=None, file_permissions_mode=None, directory_permissions_mode=None):
    self._location = location
    self._base_url = base_url
    self._file_permissions_mode = file_permissions_mode
    self._directory_permissions_mode = directory_permissions_mode
    self._root = InMemoryDirNode()
    self._resolve(self.base_location, create_if_missing=True, leaf_cls=InMemoryDirNode)
    setting_changed.connect(self._clear_cached_properties)
```

`django/django/core/files/uploadedfile.py:30`

```python
def __init__(self, file=None, name=None, content_type=None, size=None, charset=None, content_type_extra=None):
    super().__init__(file, name)
    self.size = size
    self.content_type = content_type
    self.charset = charset
    self.content_type_extra = content_type_extra
```

## 1d7f0393
verdict:

`django/django/contrib/gis/db/models/lookups.py:351`

```python
def process_rhs(self, compiler, connection):
    dist_sql, dist_params = self.process_distance(compiler, connection)
    self.template_params['value'] = dist_sql
    rhs_sql, params = super().process_rhs(compiler, connection)
    return (rhs_sql, (*params, *dist_params))
```

`django/django/contrib/postgres/search.py:66`

```python
def as_sql(self, qn, connection):
    lhs, lhs_params = self.process_lhs(qn, connection)
    rhs, rhs_params = self.process_rhs(qn, connection)
    params = (*lhs_params, *rhs_params)
    return ('%s @@ %s' % (lhs, rhs), params)
```
