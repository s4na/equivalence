"""Identify fixed Rails feature labels on one Ruby syntax node."""

import re
from collections import defaultdict

from .rails_params import name_of
from .syntax import children, field, text

# Only literal framework selectors and constants may become signal labels.
_METHODS = {
    "models": "attribute enum serialize store store_accessor normalizes accepts_nested_attributes_for",
    "validations": "validates validate validates_with validates_each validates_associated valid? invalid?",
    "callbacks": "set_callback skip_callback define_callbacks run_callbacks",
    "associations": "belongs_to has_one has_many has_and_belongs_to_many delegated_type",
    "queries": "where joins includes preload eager_load group having order reorder limit offset pluck find find_by find_by_sql find_each find_in_batches in_batches scope default_scope select_all exec_query update_all insert_all upsert_all delete_all",
    "transactions": "transaction with_lock lock! after_all_transactions_commit",
    "databases": "connects_to connected_to connected_to_many establish_connection current_role current_shard",
    "encryption": "encrypts encrypt_fixtures",
    "composite_keys": "query_constraints extract_value",
    "controllers": "params permit permit! expect expect! redirect_to redirect_back send_data send_file respond_to render head",
    "api": "api_only",
    "middleware": "middleware insert_before insert_after",
    "routes": "resources resource namespace concern concerns draw constraints direct resolve",
    "engines": "mount isolate_namespace",
    "views": "render layout content_for render_to_string",
    "helpers": "helper helper_method link_to number_to_currency url_for",
    "forms": "form_with form_for form_tag fields_for button_to",
    "cache": "cache cache_if cache_unless cache_key cache_key_with_version fresh_when stale? expires_in expires_now cache_store",
    "i18n": "translate localize with_locale locale time_zone use_zone in_time_zone",
    "jobs": "perform_later perform_now perform_all_later perform_async perform_in perform_at queue_as retry_on discard_on queue_adapter",
    "storage": "has_one_attached has_many_attached purge_later rails_blob_path active_storage",
    "mailers": "deliver_now deliver_later mail action_mailer",
    "mailboxes": "bounce_with",
    "rich_text": "has_rich_text rich_text_area",
    "cable": "stream_from stream_for broadcast_to",
    "hotwire": "turbo_frame_tag turbo_stream turbo_stream_from broadcasts_to broadcast_replace_to broadcast_append_to",
    "configuration": "load_defaults configure after_initialize to_prepare on_load",
    "autoload": "autoload autoload_paths eager_load_paths autoload_lib autoload_lib_once",
    "extensions": "delegate delegate_missing_to class_attribute mattr_accessor blank? present? presence deep_symbolize_keys constantize safe_constantize",
    "notifications": "instrument subscribe unsubscribe",
    "security": "protect_from_forgery skip_forgery_protection has_secure_password authenticate_or_request_with_http_basic authenticate_or_request_with_http_token sanitize html_safe raw content_security_policy filter_parameters",
    "sessions": "session session_store cookies flash reset_session",
    "errors": "rescue_from rescue_responses report_exception logger",
    "dynamic": "send __send__ public_send define_method define_singleton_method class_eval module_eval instance_eval eval constantize safe_constantize const_get method_missing",
}
_CONSTANTS = {
    "models": "ActiveRecord ActiveModel ApplicationRecord",
    "controllers": "ActionController ApplicationController",
    "api": "ActionController::API",
    "middleware": "Rack ActionDispatch",
    "engines": "Rails::Engine Rails::Railtie",
    "views": "ActionView",
    "i18n": "I18n",
    "jobs": "ActiveJob ApplicationJob Sidekiq SolidQueue",
    "storage": "ActiveStorage",
    "mailers": "ActionMailer ApplicationMailer",
    "mailboxes": "ActionMailbox ApplicationMailbox",
    "rich_text": "ActionText",
    "cable": "ActionCable ApplicationCable",
    "hotwire": "Turbo Stimulus",
    "extensions": "ActiveSupport::Concern ActiveSupport::CurrentAttributes",
    "notifications": "ActiveSupport::Notifications",
    "encryption": "ActiveRecord::Encryption",
    "autoload": "Zeitwerk",
}


def _index(groups):
    index = defaultdict(list)
    for group, words in groups.items():
        for key in words.split():
            index[key].append(group)
    return index


_ASSOCIATIONS = frozenset(_METHODS["associations"].split())
_CALLS = _index(_METHODS)
_NAMES = _index(_CONSTANTS)
_CALLBACK = re.compile(
    r"(?:skip_|append_|prepend_)?(?:before|after|around)_(?:action|validation|save|create|update|destroy|touch|find|initialize|rollback|(?:create_|update_|destroy_|save_)?commit|perform|enqueue)"
)
_BARE = {
    "has_secure_password",
    "protect_from_forgery",
    "skip_forgery_protection",
    "turbo_stream",
    "params",
    "session",
    "cookies",
    "flash",
}


def signals(node):
    """Yield review categories and fixed labels without exposing arguments."""
    if node.type in {"constant", "scope_resolution"}:
        name = text(node).removeprefix("::")
        for group in _NAMES.get(name, ()):
            yield group, name
        return
    if (
        node.type == "identifier"
        and node.parent
        and (
            field(node.parent, "object") == node
            or field(node.parent, "receiver") == node
            or node.parent.type in {"body_statement", "program", "block_body"}
        )
    ):
        name = text(node)
        if name in _BARE:
            for group in _CALLS[name]:
                yield group, name
        return
    if (
        node.type in {"method", "singleton_method"}
        and text(field(node, "name")) == "method_missing"
    ):
        yield "dynamic", "method_missing"
        return
    if node.type != "call":
        return
    name = text(field(node, "method"))
    receiver = (
        text(field(node, "receiver")) if name in {"t", "l", "zone", "error"} else None
    )
    for group in _CALLS.get(name, ()):
        yield group, name
    if _CALLBACK.fullmatch(name):
        yield "callbacks", name
        if name.endswith(("_enqueue", "_perform")):
            yield "jobs", name
    if name.startswith("validates_"):
        yield "validations", "validates_*"
    if name in {"t", "l"} and receiver in {"", "I18n"}:
        yield "i18n", name
    if name == "zone" and receiver == "Time":
        yield "i18n", "Time.zone"
    if name == "error" and receiver == "Rails":
        yield "errors", "Rails.error"
    if (
        name == "primary_key"
        and field(node.parent, "right")
        and field(node.parent, "right").type == "array"
    ):
        yield "composite_keys", "primary_key array"
    if name == "create_table" and any(
        name_of(field(arg, "key")) == "primary_key"
        and field(arg, "value")
        and field(arg, "value").type in {"array", "symbol_array"}
        for arg in children(field(node, "arguments"))
        if arg.type == "pair"
    ):
        yield "composite_keys", "primary_key array"
    if name in _ASSOCIATIONS:
        yield from _association_signals(name, node)
    if name in {"pin", "pin_all_from"}:
        args = children(field(node, "arguments"))
        if args and (name_of(args[0]) or "").startswith("@hotwired/"):
            yield "hotwire", "Hotwire import"


def _association_signals(name, node):
    """Distinguish callbacks from the default belongs_to presence check."""
    options = {
        name_of(field(arg, "key")): field(arg, "value")
        for arg in children(field(node, "arguments"))
        if arg.type == "pair"
    }
    for option in sorted(
        options.keys()
        & {
            "before_add",
            "after_add",
            "before_remove",
            "after_remove",
            "dependent",
            "touch",
            "autosave",
            "counter_cache",
        }
    ):
        yield "callbacks", option
    if (
        name == "belongs_to"
        and text(options.get("optional")) != "true"
        and text(options.get("required")) != "false"
    ):
        yield "validations", "belongs_to presence"
