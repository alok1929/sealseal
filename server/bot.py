"""Minimal Pipecat voice bot: Cartesia STT, Deepgram TTS, OpenAI LLM, AudioSeal on TTS output."""

from __future__ import annotations

import asyncio

from loguru import logger
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import TTSSpeakFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker, ProcessorUnusablePolicy
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.serializers.protobuf import ProtobufFrameSerializer
from pipecat.services.cartesia.stt import CartesiaSTTService, CartesiaSTTSettings
from pipecat.services.deepgram.tts import DeepgramTTSService, DeepgramTTSSettings
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)
from pipecat.turns.user_start import VADUserTurnStartStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.workers.runner import WorkerRunner
from starlette.websockets import WebSocket

from audioseal_settings import AudioSealSettings
from config import (
    CARTESIA_API_KEY,
    DEEPGRAM_API_KEY,
    GREETING,
    OPENAI_API_KEY,
    SAMPLE_RATE,
    SYSTEM_PROMPT,
)
from watermark import AudioSealWatermarkProcessor, preload_audioseal_generator

_CARTESIA_STT_MODEL = "ink-whisper"
_DEEPGRAM_TTS_VOICE = "aura-asteria-en"
_OPENAI_MODEL = "gpt-4o-mini"


async def run_bot(websocket: WebSocket, *, call_id: str) -> None:
    serializer = ProtobufFrameSerializer()
    transport = FastAPIWebsocketTransport(
        websocket=websocket,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            add_wav_header=False,
            serializer=serializer,
        ),
    )

    vad = SileroVADAnalyzer(sample_rate=SAMPLE_RATE)

    stt = CartesiaSTTService(
        api_key=CARTESIA_API_KEY,
        settings=CartesiaSTTSettings(model=_CARTESIA_STT_MODEL, language="en"),
    )
    tts = DeepgramTTSService(
        api_key=DEEPGRAM_API_KEY,
        settings=DeepgramTTSSettings(voice=_DEEPGRAM_TTS_VOICE),
    )
    llm = OpenAILLMService(api_key=OPENAI_API_KEY, model=_OPENAI_MODEL)

    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    context = LLMContext(messages)
    user_params = LLMUserAggregatorParams(
        vad_analyzer=vad,
        user_turn_strategies=UserTurnStrategies(start=[VADUserTurnStartStrategy()]),
    )
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context, user_params=user_params
    )

    seal_settings = AudioSealSettings.from_env()
    watermark = AudioSealWatermarkProcessor(
        call_id=call_id,
        settings=seal_settings,
        tts_provider="deepgram",
    )

    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            user_aggregator,
            llm,
            tts,
            watermark,
            transport.output(),
            assistant_aggregator,
        ]
    )

    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=SAMPLE_RATE,
            audio_out_sample_rate=SAMPLE_RATE,
            enable_metrics=False,
            enable_usage_metrics=False,
        ),
        idle_timeout_secs=None,
        processor_unusable_policy=ProcessorUnusablePolicy.END,
    )

    @transport.event_handler("on_client_connected")
    async def on_client_connected(_t: object, _c: object) -> None:
        logger.info("Client connected call_id={}", call_id)
        text = GREETING.strip()
        if text:
            await worker.queue_frames([TTSSpeakFrame(text)])

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(_t: object, _c: object) -> None:
        logger.info("Client disconnected call_id={}", call_id)
        await worker.cancel()

    runner = WorkerRunner(handle_sigint=False)
    logger.info("Pipeline start call_id={} rate={}Hz", call_id, SAMPLE_RATE)
    await runner.add_workers(worker)
    await runner.run()