"""HTTP POST handlers for intake, chat configuration and chat branches."""

from __future__ import annotations

import json


def _chat(handler):
    chat = handler.manager.chat
    if chat is None:
        handler._json({"error": "chat is unavailable"}, 503)
    return chat


_INVALID_MODEL = object()


def _model_or_error(handler, chat, body):
    model = body.get("model") if isinstance(body.get("model"), str) else None
    try:
        chat.check_model(model)
    except Exception as error:  # noqa: BLE001 — exact config failures are client errors
        handler._json(
            {"error": str(error), "code": getattr(error, "code", "CHAT_PROVIDER_UNAVAILABLE")},
            400,
        )
        return _INVALID_MODEL
    return model


def post_intake(handler):
    mgr = handler.manager
    if mgr.runtime is None:
        return handler._json({"error": f"live mode unavailable: {mgr.runtime_error}"}, 503)
    body = handler._read_body()
    message = str(body.get("message") or "")
    spec = body.get("spec") if isinstance(body.get("spec"), dict) else {}
    choice = body.get("choice") if isinstance(body.get("choice"), dict) else None
    history = body.get("history") if isinstance(body.get("history"), list) else []
    if len(json.dumps(spec, ensure_ascii=False).encode("utf-8")) > 4096:
        return handler._json({"error": "spec is too large"}, 400)
    try:
        turn = mgr.runtime.clarify(
            message=message,
            history=history[-20:],
            spec=spec,
            choice=choice,
            template=str(body.get("template") or ""),
        )
    except Exception as error:  # noqa: BLE001
        return handler._json({"error": f"intake failed: {error}"}, 400)
    return handler._json(turn)


def post_chat_config(handler):
    chat = _chat(handler)
    if chat is None:
        return None
    body = handler._read_body()
    provider = body.get("provider")
    if provider is not None and not isinstance(provider, str):
        return handler._json({"error": "provider must be a string"}, 400)
    default_model = body.get("default_model")
    if default_model is not None and not isinstance(default_model, str):
        return handler._json({"error": "default_model must be a string"}, 400)
    delete_provider = body.get("delete_provider", False)
    if not isinstance(delete_provider, bool):
        return handler._json({"error": "delete_provider must be boolean"}, 400)
    values = body.get("values")
    if values is not None and not isinstance(values, dict):
        return handler._json({"error": "values must be an object"}, 400)
    if len(json.dumps(body, ensure_ascii=False).encode("utf-8")) > 8192:
        return handler._json({"error": "config payload is too large"}, 400)
    try:
        snapshot = chat.update_config(
            provider=provider, values=values, default_model=default_model,
            delete_provider=delete_provider,
        )
    except Exception as error:  # noqa: BLE001 — validation errors are 400s
        return handler._json(
            {"error": str(error), "code": getattr(error, "code", "CHAT_CONFIG_INVALID")}, 400,
        )
    return handler._json(snapshot)


def post_chat_config_test(handler):
    """Operator-initiated connectivity check for one configured provider."""
    chat = _chat(handler)
    if chat is None:
        return None
    body = handler._read_body()
    provider = body.get("provider")
    if not isinstance(provider, str) or not provider.strip():
        return handler._json({"error": "provider must be a non-empty string"}, 400)
    return handler._json(chat.test_provider(provider))


def post_chat_send(handler):
    chat = _chat(handler)
    if chat is None:
        return None
    body = handler._read_body()
    text = body.get("text")
    if not isinstance(text, str):
        return handler._json({"error": "text must be a string"}, 400)
    thread_id = body.get("threadId")
    if thread_id is not None and not isinstance(thread_id, str):
        return handler._json({"error": "threadId must be a string"}, 400)
    model = _model_or_error(handler, chat, body)
    if model is _INVALID_MODEL:
        return None
    effort = body.get("effort")
    if effort is not None and effort not in ("low", "medium", "high"):
        return handler._json({"error": "effort must be low/medium/high"}, 400)
    approval = body.get("approval")
    if approval is not None and approval not in ("off", "consequential", "all"):
        return handler._json({"error": "approval must be off/consequential/all"}, 400)
    events = chat.send(
        thread_id=thread_id, text=text, attachments=body.get("attachments"), model=model,
        approval=approval, effort=effort,
    )
    return handler._stream_chat(events)


def apply_chat_budget(handler, chat, thread_id: str):
    """对话扩额的唯一实现：主 Chat 与治理 Chat 共用同一段规则。

    ``chat`` 由调用方给出（``manager.chat`` 或 ``handler.gov_chat``）；身份从
    服务端取，请求体不能自称操作员。与 Work 的控制面同一条规则：
    ``plan_adjustment`` 限制单次追加不超过 base 的一半、累计不超过 2x base；
    ``requestId`` 让重复点击幂等，同一个 id 换一组数字则拒绝。模型侧没有
    对应的工具——扩额只能由操作员发起。
    """
    from flowagent.core.contracts import AgentError

    body = handler._read_body() or {}
    requested = {}
    for field, dimension in (
        ("maxCalls", "calls"),
        ("maxReads", "reads"),
        ("maxCostMicrousd", "cost_microusd"),
        ("maxTokens", "tokens"),
    ):
        if body.get(field) is not None:
            requested[dimension] = body[field]
    principal = (handler._operator_principal()
                 if hasattr(handler, "_operator_principal")
                 else {"operator": "console-operator", "auth": "unknown"})
    try:
        record = chat.adjust_budget(
            thread_id,
            reason=body.get("reason"),
            request_id=body.get("requestId"),
            total=requested or None,
            operator=principal["operator"],
            auth=principal["auth"],
        )
    except AgentError as error:
        if error.code == "CHAT_THREAD_NOT_FOUND":
            status = 404
        elif error.code in ("CHAT_BUDGET_CONFLICT", "CHAT_BUDGET_CAP_REACHED",
                            "CHAT_BUDGET_BELOW_USAGE"):
            status = 409
        else:
            status = 400
        return handler._json({"error": error.message, "code": error.code}, status)
    return handler._json({"ok": True, **record})


def post_chat_budget(handler, thread_id: str):
    """主 Chat 的扩额入口（实现见 :func:`apply_chat_budget`）。

    请求体：``{reason, requestId?, maxCalls?, maxReads?, maxCostMicrousd?,
    maxTokens?}``。
    """
    chat = _chat(handler)
    if chat is None:
        return None
    return apply_chat_budget(handler, chat, thread_id)


def post_chat_stop(handler, thread_id: str):
    chat = _chat(handler)
    if chat is None:
        return None
    body = handler._read_body()
    assistant_id = body.get("assistantId") if isinstance(body, dict) else None
    if not isinstance(assistant_id, str) or not assistant_id:
        return handler._json({"error": "assistantId is required"}, 400)
    if not chat.stop_turn(thread_id, assistant_id):
        return handler._json({"error": "turn is no longer active"}, 404)
    return handler._json({"stopRequested": True}, 202)


def post_chat_tool_status(handler, thread_id: str):
    chat = _chat(handler)
    if chat is None:
        return None
    body = handler._read_body()
    approval_id = body.get("approvalId") if isinstance(body, dict) else None
    if not isinstance(approval_id, str) or not approval_id:
        return handler._json({"error": "approvalId is required"}, 400)
    return handler._json({"pending": chat.approval_pending(thread_id, approval_id)})


def post_chat_tool_decision(handler, thread_id: str):
    """写工具的逐调用审批：允许/拒绝（可记住本回合）。"""
    chat = _chat(handler)
    if chat is None:
        return None
    body = handler._read_body()
    approval_id = body.get("approvalId") if isinstance(body, dict) else None
    if not isinstance(approval_id, str) or not approval_id:
        return handler._json({"error": "approvalId is required"}, 400)
    allow = body.get("allow")
    remember = body.get("remember", False)
    if not isinstance(allow, bool) or not isinstance(remember, bool) or (remember and not allow):
        return handler._json({"error": "invalid approval decision"}, 400)
    decision = chat.decide_tool(thread_id, approval_id, allow, remember)
    if decision is None:
        return handler._json({"error": "approval not found"}, 404)
    return handler._json({"ok": True, "decision": decision})



def apply_tool_recovery(handler, chat, thread_id: str):
    """对账的唯一实现：主 Chat 与治理 Chat 共用同一段身份与证据规则。

    ``chat`` 由调用方给出（``manager.chat`` 或 ``gov_chat``）；身份从服务端
    取，证据按同一套规则校验，冲突按同一状态码拒绝。
    """
    body = handler._read_body()
    call_id = str(body.get("callId") or "").strip()
    if not call_id:
        return handler._json({"error": "callId is required"}, 400)
    side_effect = str(body.get("sideEffect") or "")
    # The operator is whoever the server authenticated; a body field cannot
    # name it. (A request that sends "operator" is ignored on purpose.)
    principal = (handler._operator_principal()
                 if hasattr(handler, "_operator_principal")
                 else {"operator": "console-operator", "auth": "unknown"})
    from flowagent.core.contracts import AgentError

    try:
        record = chat.reconcile_tool_call(
            thread_id, call_id, side_effect=side_effect,
            evidence=body.get("evidence"), operator=principal["operator"],
            auth=principal["auth"],
        )
    except AgentError as error:
        if error.code == "CHAT_CALL_NOT_FOUND":
            status = 404
        elif error.code == "CHAT_RECONCILIATION_CONFLICT":
            status = 409
        else:
            status = 400
        return handler._json({"error": error.message, "code": error.code}, status)
    return handler._json({"ok": True, "record": record})


def post_chat_tool_recovery(handler, thread_id: str):
    """主 Chat 的对账入口（实现见 :func:`apply_tool_recovery`）。"""
    chat = _chat(handler)
    if chat is None:
        return None
    return apply_tool_recovery(handler, chat, thread_id)


def post_chat_confirm(handler, thread_id: str):
    mgr = handler.manager
    chat = _chat(handler)
    if chat is None:
        return None
    if mgr.runtime is None:
        return handler._json({"error": f"live mode unavailable: {mgr.runtime_error}"}, 503)
    body = handler._read_body()
    message_id = str(body.get("messageId") or "").strip()
    if not message_id:
        return handler._json({"error": "messageId is required"}, 400)
    try:
        thread = chat.get_thread(thread_id)
    except Exception as error:  # noqa: BLE001 — no such thread is a 404, not a 500
        return handler._json({"error": str(error)}, 404)
    message = next((item for item in thread["messages"] if item["id"] == message_id), None)
    if message is None:
        return handler._json({"error": "no such message"}, 404)
    action = message.get("action") or {}
    if not action:
        return handler._json({"error": "this message carries no execution proposal"}, 400)
    if message.get("run"):
        return handler._json(
            {"error": "proposal already started", "runId": (message["run"] or {}).get("id")}, 409,
        )
    original_action_goal = str(action.get("goal") or "").strip()
    try:
        action = mgr.merge_chat_action(
            action,
            goal=body.get("goal") if isinstance(body.get("goal"), str) else None,
            mode=body.get("mode") if isinstance(body.get("mode"), str) else None,
            sources=body.get("sources") if isinstance(body.get("sources"), list) else None,
        )
    except ValueError as exc:
        return handler._json({"error": str(exc)}, 400)
    template = "general-research"
    try:
        scenario = mgr.runtime.get_scenario(template)
    except Exception:
        return handler._json({"error": f"unknown template {template!r}"}, 400)
    objective = str(action["goal"]).strip()
    spec = {
        "version": "fcode.intake/v1",
        "task": template,
        "mode": str(action.get("mode") or "script"),
        "source": "chat-action",
    }
    if action.get("sources"):
        spec["sources"] = list(action["sources"])
    try:
        spec = mgr.resolve_task_spec(objective, template, spec)
    except ValueError as exc:
        return handler._json({"error": str(exc)}, 400)
    approval = str(body.get("approval") or "consequential")
    if approval not in ("off", "consequential", "all"):
        return handler._json({"error": "approval must be off, consequential or all"}, 400)
    try:
        from flowagent.core.task_context import freeze_origin

        mgr.validate_delegation_spec(spec, scenario)
        spec["origin_thread"] = freeze_origin(thread, message_id, "assistant")
        # Re-derive the task contract now that the frozen conversation is in
        # the spec: the last real user turn becomes the authoritative source
        # for goalContract even if the model's execution goal narrowed it.
        if objective != original_action_goal:
            # The operator explicitly rewrote the goal in the confirmation
            # card; that edit is the new instruction and overrides the older
            # chat turn for the requested-deliverable contract. Persist it on
            # the spec so later resolve passes (create/validate) derive the
            # same contract instead of falling back to the old chat turn.
            spec["userGoal"] = objective[:2000]
        spec = mgr.resolve_task_spec(objective, template, spec)
    except ValueError as exc:
        return handler._json({"error": str(exc)}, 400)
    model_field = body.get("model")
    effort_field = body.get("effort")
    try:
        model_key, effort = mgr.resolve_model(
            model_field if isinstance(model_field, str) else None,
            effort_field if isinstance(effort_field, str) else None,
        )
    except ValueError as exc:
        return handler._json({"error": str(exc)}, 400)
    run = mgr.create(objective, template, approval, spec, model_key=model_key, effort=effort)
    try:
        chat.link_run(thread_id, message_id, run.id, goal=objective,
                      mode=str(spec.get("mode") or action["mode"]))
    except Exception as error:  # noqa: BLE001 — the run exists; report the anchor failure
        return handler._json(
            {"error": f"run {run.id} started but the thread anchor failed: {error}"}, 500,
        )
    return handler._json({"run": run.to_json(detail=True)}, 202)


def post_chat_edit(handler, thread_id: str):
    chat = _chat(handler)
    if chat is None:
        return None
    body = handler._read_body()
    text = body.get("text")
    message_id = body.get("messageId")
    if not isinstance(text, str) or not isinstance(message_id, str):
        return handler._json({"error": "text and messageId are required strings"}, 400)
    model = _model_or_error(handler, chat, body)
    if model is _INVALID_MODEL:
        return None
    effort = body.get("effort")
    if effort is not None and effort not in ("low", "medium", "high"):
        return handler._json({"error": "effort must be low/medium/high"}, 400)
    events = chat.edit(
        thread_id=thread_id,
        message_id=message_id,
        text=text,
        attachments=body.get("attachments"),
        model=model,
        effort=effort,
    )
    return handler._stream_chat(events)


def post_chat_regenerate(handler, thread_id: str):
    chat = _chat(handler)
    if chat is None:
        return None
    body = handler._read_body()
    message_id = body.get("messageId")
    if not isinstance(message_id, str):
        return handler._json({"error": "messageId must be a string"}, 400)
    model = _model_or_error(handler, chat, body)
    if model is _INVALID_MODEL:
        return None
    effort = body.get("effort")
    if effort is not None and effort not in ("low", "medium", "high"):
        return handler._json({"error": "effort must be low/medium/high"}, 400)
    events = chat.regenerate(thread_id=thread_id, message_id=message_id, model=model, effort=effort)
    return handler._stream_chat(events)


def post_chat_memory(handler):
    """操作员长期记忆：/remember 或设置页写入（M1 只收操作员明示内容）。"""
    chat = _chat(handler)
    if chat is None:
        return None
    body = handler._read_body()
    text = body.get("text")
    if not isinstance(text, str):
        return handler._json({"error": "text must be a string"}, 400)
    try:
        entry = chat.memory.remember(text, source="operator")
    except ValueError as error:
        return handler._json({"error": str(error)}, 400)
    return handler._json({"memory": entry, "count": chat.memory.count()})


def post_chat_memory_delete(handler):
    chat = _chat(handler)
    if chat is None:
        return None
    body = handler._read_body()
    entry_id = body.get("id")
    if not isinstance(entry_id, str) or not entry_id:
        return handler._json({"error": "id must be a string"}, 400)
    if not chat.memory.forget(entry_id):
        return handler._json({"error": "memory not found"}, 404)
    return handler._json({"ok": True, "count": chat.memory.count()})

def post_intake_classify(handler):
    """旧 S-B 兼容端点：现在由 intent router 统一回答。

    之前它 import 的 ``classify_composer_text`` 并不存在（请求时 500）。
    兼容形状 {"intent": "chat" | "task"}：clarify/work 都算有执行倾向。
    """
    body = handler._read_body()
    message = str(body.get("message") or "")[:120]
    if not message.strip():
        return handler._json({"error": "message is required"}, 400)
    from flowagent.intent_router import route_intent

    decision = route_intent(message, {})
    return handler._json({
        "intent": "chat" if decision["route"] == "chat" else "task",
        "route": decision["route"],
        "via": decision["via"],
    })


def post_intake_route(handler):
    """Work 入口三分流：确定性规则 + 可选语义分类器。

    分类器只在环境变量 FCODE_INTENT_CLASSIFIER=1 且请求带 classify:true 时
    使用默认对话模型（mock 永不伪造分类）；失败/缺位一律落到确定性结果，
    歧义输入不会因为分类器故障自动变成 Run。路由结果不改变工具授权。
    """
    import os

    body = handler._read_body()
    message = str(body.get("message") or "")
    if not message.strip():
        return handler._json({"error": "message is required"}, 400)
    context = body.get("context")
    context = context if isinstance(context, dict) else {}
    classifier = None
    model_name = None
    classifier_note = "deterministic-only"
    if body.get("classify") and os.environ.get("FCODE_INTENT_CLASSIFIER") == "1":
        chat = getattr(handler.manager, "chat", None)
        if chat is None:
            classifier_note = "chat-service-unavailable"
        else:
            config, provider = chat.router_provider()
            if provider is None:
                classifier_note = "mock-or-unavailable"
            else:
                from flowagent.intent_router import classifier_from_provider

                classifier = classifier_from_provider(provider)
                model_name = config.model
                classifier_note = "enabled"
    from flowagent.intent_router import intent_router_version, route_intent

    decision = route_intent(message, context, classifier=classifier, model_name=model_name)
    return handler._json({
        "decision": decision,
        "router_version": intent_router_version(),
        "classifier": classifier_note,
    })
