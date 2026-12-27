"""Trace one controller action, its callbacks and the implicit view."""

from .rails_views import render_action


def pending_response(guards, responses):
    """Find which guards decide whether an action or implicit view can run."""
    if not responses:
        return None
    if len(set(responses)) == 1:
        return responses[0]
    pending = [g for response in responses if response for g in response]
    return tuple(dict.fromkeys([*guards, *pending]))


def _invoke(ctx, env, name, *, before=False):
    method = ctx.controller.methods.get(name)
    if method is None:
        ctx.gap("unresolved callback: " + name)
        return None
    if before:
        ctx.before_method = method.id
    try:
        return ctx.invoke(name, method, env, [], [])
    finally:
        ctx.before_method = None


def _optional(ctx, env, callback):
    """Keep both the skipped path and the paths that ran the callback."""
    condition = callback.condition
    predicate = _invoke(ctx, env, condition.name)
    if ctx.implicit != ():
        # A condition may itself respond. The callback's effect on
        # termination cannot be inferred from the condition's truthiness.
        ctx.gap("response inside a callback condition", condition.node)
        ctx.implicit = ()
    guard = ctx.emit("guard", condition.kind, condition.node, [predicate])
    original = ctx.writes
    local = env.copy()
    ctx.writes = original.copy()
    ctx.guards.append(guard)
    _invoke(ctx, local, callback.name, before=callback.phase == "before")
    ctx.guards.pop()
    if ctx.implicit is None:
        # Only the path which skipped this callback can reach the action.
        ctx.writes = original
        ctx.implicit = (guard,)
        return
    if ctx.implicit:
        ctx.implicit = tuple(dict.fromkeys((guard, *ctx.implicit)))
    ctx.merge_writes([original, ctx.writes], callback.node, [guard])
    ctx.merge_locals(env, [env.copy(), local], callback.node, [guard])


def _follow(ctx, env, callback):
    if callback.condition:
        _optional(ctx, env, callback)
    else:
        _invoke(ctx, env, callback.name, before=callback.phase == "before")


def _before(ctx, env):
    for callback in ctx.controller.action_callbacks:
        if callback.phase != "before":
            continue
        _follow(ctx, env, callback)
        if ctx.implicit is None:
            return False
        ctx.guards.extend(ctx.implicit)
        ctx.implicit = ()
    return True


def _after(ctx, env):
    # Rails unwinds after filters in reverse order. These are candidate
    # effects only, since exceptions and around filters may prevent them.
    ctx.implicit = ()
    ctx.in_after = True
    try:
        for callback in reversed(ctx.controller.action_callbacks):
            if callback.phase == "after":
                _follow(ctx, env, callback)
    finally:
        ctx.in_after = False


def run_action(ctx, action, target):
    """Only paths still awaiting a response reach the implicit view."""
    env = {}
    if not _before(ctx, env):
        return
    ctx.invoke(action, target, env, [], [])
    if ctx.implicit is not None:
        depth = len(ctx.guards)
        ctx.guards.extend(ctx.implicit)
        render_action(ctx, env)
        del ctx.guards[depth:]
    _after(ctx, env)
