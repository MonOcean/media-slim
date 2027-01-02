"""Data models shared by MediaSlim's pure core rules.

This is a faithful Python port of ``src/MediaSlim.Core/Models.cs`` (plus the
signal/assessment records declared next to ``QualityPolicy``).  Field names are
snake_case in Python; enum values match the uppercase snake-case strings the
C# JSON serializer emits (``VERY_LOW``, ``AFTER_CONVERSION``, ...).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


#: Value of ``QualityPolicy.Version``.  Kept here so model defaults do not need
#: a circular import of ``quality.py``.
QUALITY_POLICY_VERSION = "quality-policy-v11"


class _StrEnum(str, Enum):
    """String enum whose values mirror the C# JSON wire format.

    ``str(member)`` returns the value (not ``"Class.MEMBER"``), and
    camel/Pascal-case names from the C# source are accepted as aliases both as
    attributes (``MediaMode.Image``) and for value lookups
    (``MediaMode("Image")`` -> ``MediaMode.IMAGE``).
    """

    def __str__(self) -> str:
        return str(self.value)

    @property
    def csharp_name(self) -> str:
        """The C# ``ToString()`` name (``VeryLow``, ``PacketEstimate``, ...)."""
        return "".join(part.capitalize() for part in self.name.split("_"))

    @classmethod
    def _missing_(cls, value: object):
        if isinstance(value, str):
            normalized = (
                value.strip().replace("-", "_").replace(" ", "_").upper()
            )
            compact = normalized.replace("_", "")
            for name, member in cls.__members__.items():
                if (
                    name.upper() == normalized
                    or name.replace("_", "").upper() == compact
                ):
                    return member
        return None


class MediaMode(_StrEnum):
    IMAGE = "IMAGE"
    VIDEO = "VIDEO"

    # C# spelling aliases.
    Image = "IMAGE"
    Video = "VIDEO"


class CleanupMode(_StrEnum):
    AFTER_CONVERSION = "AFTER_CONVERSION"
    ON_COMMIT = "ON_COMMIT"
    KEEP_SOURCE = "KEEP_SOURCE"
    TRASH = "TRASH"

    AfterConversion = "AFTER_CONVERSION"
    OnCommit = "ON_COMMIT"
    KeepSource = "KEEP_SOURCE"
    Trash = "TRASH"


class JobStatus(_StrEnum):
    DRAFT = "DRAFT"
    SCANNING = "SCANNING"
    ANALYZING = "ANALYZING"
    PREFLIGHTING = "PREFLIGHTING"
    READY = "READY"
    RUNNING = "RUNNING"
    CLEANING = "CLEANING"
    COMPLETED = "COMPLETED"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"

    Draft = "DRAFT"
    Scanning = "SCANNING"
    Analyzing = "ANALYZING"
    Preflighting = "PREFLIGHTING"
    Ready = "READY"
    Running = "RUNNING"
    Cleaning = "CLEANING"
    Completed = "COMPLETED"
    Partial = "PARTIAL"
    Failed = "FAILED"
    Cancelled = "CANCELLED"


class FileState(_StrEnum):
    QUEUED = "QUEUED"
    ENCODING = "ENCODING"
    VERIFYING = "VERIFYING"
    COMMITTING = "COMMITTING"
    COMMITTED = "COMMITTED"
    CLEANUP_PENDING = "CLEANUP_PENDING"
    CLEANING = "CLEANING"
    CLEANED = "CLEANED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    CLEANUP_FAILED = "CLEANUP_FAILED"
    CANCELLED = "CANCELLED"

    Queued = "QUEUED"
    Encoding = "ENCODING"
    Verifying = "VERIFYING"
    Committing = "COMMITTING"
    Committed = "COMMITTED"
    CleanupPending = "CLEANUP_PENDING"
    Cleaning = "CLEANING"
    Cleaned = "CLEANED"
    Failed = "FAILED"
    Skipped = "SKIPPED"
    CleanupFailed = "CLEANUP_FAILED"
    Cancelled = "CANCELLED"


class SourceQualityTier(_StrEnum):
    NORMAL = "NORMAL"
    LOW = "LOW"
    VERY_LOW = "VERY_LOW"

    Normal = "NORMAL"
    Low = "LOW"
    VeryLow = "VERY_LOW"


class BitrateSource(_StrEnum):
    NONE = "NONE"
    STREAM = "STREAM"
    PACKET_ESTIMATE = "PACKET_ESTIMATE"
    TOTAL_UPPER_BOUND = "TOTAL_UPPER_BOUND"

    None_ = "NONE"
    Stream = "STREAM"
    PacketEstimate = "PACKET_ESTIMATE"
    TotalUpperBound = "TOTAL_UPPER_BOUND"


class MediaKind(_StrEnum):
    """Detected source kind (not used by the pure quality/metadata rules)."""

    UNKNOWN = "UNKNOWN"
    JPEG = "JPEG"
    PNG = "PNG"
    TIFF = "TIFF"
    BMP = "BMP"
    WEBP = "WEBP"
    GIF = "GIF"
    HEIC = "HEIC"
    AVIF = "AVIF"
    RAW = "RAW"
    OTHER_IMAGE = "OTHER_IMAGE"
    MP4 = "MP4"
    MOV = "MOV"
    MKV = "MKV"
    AVI = "AVI"
    WEBM = "WEBM"
    FLV = "FLV"
    MPEG_TS = "MPEG_TS"
    WMV = "WMV"
    OTHER_VIDEO = "OTHER_VIDEO"
    SIDECAR = "SIDECAR"

    Unknown = "UNKNOWN"
    Jpeg = "JPEG"
    Png = "PNG"
    Tiff = "TIFF"
    Bmp = "BMP"
    WebP = "WEBP"
    Gif = "GIF"
    Heic = "HEIC"
    Avif = "AVIF"
    Raw = "RAW"
    OtherImage = "OTHER_IMAGE"
    Mp4 = "MP4"
    Mov = "MOV"
    Mkv = "MKV"
    Avi = "AVI"
    WebM = "WEBM"
    Flv = "FLV"
    MpegTs = "MPEG_TS"
    Wmv = "WMV"
    OtherVideo = "OTHER_VIDEO"
    Sidecar = "SIDECAR"


class ErrorCodes:
    """Stable machine-readable reason codes used by reports and the task DB."""

    TARGET_EXISTS = "TARGET_EXISTS"
    ORIG_EXISTS = "ORIG_EXISTS"
    LOW_GAIN = "LOW_GAIN"
    UNSUPPORTED = "UNSUPPORTED"
    UNSUPPORTED_FORMAT = "UNSUPPORTED_FORMAT"
    ALREADY_EFFICIENT = "ALREADY_EFFICIENT"
    SOURCE_ALREADY_GOOD = "SOURCE_ALREADY_GOOD"
    LOSSLESS_UNSUPPORTED = "LOSSLESS_UNSUPPORTED"
    HARDWARE_HDR_UNSUPPORTED = "HARDWARE_HDR_UNSUPPORTED"
    HARDWARE_UNSUPPORTED_FORMAT = "HARDWARE_UNSUPPORTED_FORMAT"
    DOLBY_VISION = "DOLBY_VISION"
    HDR_IMAGE_UNSUPPORTED = "HDR_IMAGE_UNSUPPORTED"
    RAW_UNSUPPORTED = "RAW_UNSUPPORTED"
    ANIMATED_UNSUPPORTED = "ANIMATED_UNSUPPORTED"
    ZERO_LENGTH = "ZERO_LENGTH"
    HIDDEN_OR_SYSTEM = "HIDDEN_OR_SYSTEM"
    EXCLUDED_DIRECTORY = "EXCLUDED_DIRECTORY"
    APPLICATION_TEMP = "APPLICATION_TEMP"
    FINGERPRINT_DATABASE = "FINGERPRINT_DATABASE"
    SIDECAR_NEEDS_REVIEW = "SIDECAR_NEEDS_REVIEW"
    SIDECAR_LINKED = "SIDECAR_LINKED"
    METADATA_UNSUPPORTED = "METADATA_UNSUPPORTED"
    VIDEO_METADATA_UNSUPPORTED = "VIDEO_METADATA_UNSUPPORTED"
    METADATA_MISMATCH = "METADATA_MISMATCH"
    METADATA_READ_FAILED = "METADATA_READ_FAILED"
    AUDIO_UNSUPPORTED = "AUDIO_UNSUPPORTED"
    SUBTITLE_UNSUPPORTED = "SUBTITLE_UNSUPPORTED"
    VFR_UNSUPPORTED = "VFR_UNSUPPORTED"
    ROTATION_UNSUPPORTED = "ROTATION_UNSUPPORTED"
    VIDEO_STREAM_UNSUPPORTED = "VIDEO_STREAM_UNSUPPORTED"
    ATTACHMENT_UNSUPPORTED = "ATTACHMENT_UNSUPPORTED"
    DATA_STREAM_UNSUPPORTED = "DATA_STREAM_UNSUPPORTED"
    SOURCE_CHANGED = "SOURCE_CHANGED"
    SOURCE_MISSING = "SOURCE_MISSING"
    SOURCE_UNREADABLE = "SOURCE_UNREADABLE"
    ENCODE_FAILED = "ENCODE_FAILED"
    VERIFY_FAILED = "VERIFY_FAILED"
    DECODE_FAILED = "DECODE_FAILED"
    OUTPUT_MISSING = "OUTPUT_MISSING"
    OUTPUT_MISMATCH = "OUTPUT_MISMATCH"
    ACTUAL_PARAMS_MISMATCH = "ACTUAL_PARAMS_MISMATCH"
    COMMIT_FAILED = "COMMIT_FAILED"
    COMMIT_UNKNOWN = "COMMIT_UNKNOWN"
    INTERRUPTED_ROLLED_BACK = "INTERRUPTED_ROLLED_BACK"
    CLEANUP_FAILED = "CLEANUP_FAILED"
    CLEANUP_VERIFICATION_FAILED = "CLEANUP_VERIFICATION_FAILED"
    FEATURE_FAILED = "FEATURE_FAILED"
    FILE_BUSY = "FILE_BUSY"
    CANCELLED = "CANCELLED"
    PROBE_FAILED = "PROBE_FAILED"
    INSUFFICIENT_SPACE = "INSUFFICIENT_SPACE"
    TOOL_MISSING = "TOOL_MISSING"
    INVALID_SOURCE_GEOMETRY = "INVALID_SOURCE_GEOMETRY"

    # C# spelling aliases (source members are PascalCase).
    TargetExists = TARGET_EXISTS
    OrigExists = ORIG_EXISTS
    LowGain = LOW_GAIN
    Unsupported = UNSUPPORTED
    UnsupportedFormat = UNSUPPORTED_FORMAT
    AlreadyEfficient = ALREADY_EFFICIENT
    SourceAlreadyGood = SOURCE_ALREADY_GOOD
    LosslessUnsupported = LOSSLESS_UNSUPPORTED
    HardwareHdrUnsupported = HARDWARE_HDR_UNSUPPORTED
    HardwareUnsupportedFormat = HARDWARE_UNSUPPORTED_FORMAT
    DolbyVision = DOLBY_VISION
    HdrImageUnsupported = HDR_IMAGE_UNSUPPORTED
    RawUnsupported = RAW_UNSUPPORTED
    AnimatedUnsupported = ANIMATED_UNSUPPORTED
    ZeroLength = ZERO_LENGTH
    HiddenOrSystem = HIDDEN_OR_SYSTEM
    ExcludedDirectory = EXCLUDED_DIRECTORY
    ApplicationTemp = APPLICATION_TEMP
    FingerprintDatabase = FINGERPRINT_DATABASE
    SidecarNeedsReview = SIDECAR_NEEDS_REVIEW
    SidecarLinked = SIDECAR_LINKED
    MetadataUnsupported = METADATA_UNSUPPORTED
    VideoMetadataUnsupported = VIDEO_METADATA_UNSUPPORTED
    MetadataMismatch = METADATA_MISMATCH
    MetadataReadFailed = METADATA_READ_FAILED
    AudioUnsupported = AUDIO_UNSUPPORTED
    SubtitleUnsupported = SUBTITLE_UNSUPPORTED
    VfrUnsupported = VFR_UNSUPPORTED
    RotationUnsupported = ROTATION_UNSUPPORTED
    VideoStreamUnsupported = VIDEO_STREAM_UNSUPPORTED
    AttachmentUnsupported = ATTACHMENT_UNSUPPORTED
    DataStreamUnsupported = DATA_STREAM_UNSUPPORTED
    SourceChanged = SOURCE_CHANGED
    SourceMissing = SOURCE_MISSING
    SourceUnreadable = SOURCE_UNREADABLE
    EncodeFailed = ENCODE_FAILED
    VerifyFailed = VERIFY_FAILED
    DecodeFailed = DECODE_FAILED
    OutputMissing = OUTPUT_MISSING
    OutputMismatch = OUTPUT_MISMATCH
    ActualParamsMismatch = ACTUAL_PARAMS_MISMATCH
    CommitFailed = COMMIT_FAILED
    CommitUnknown = COMMIT_UNKNOWN
    InterruptedRolledBack = INTERRUPTED_ROLLED_BACK
    CleanupFailed = CLEANUP_FAILED
    CleanupVerificationFailed = CLEANUP_VERIFICATION_FAILED
    FeatureFailed = FEATURE_FAILED
    FileBusy = FILE_BUSY
    Canceled = CANCELLED
    ProbeFailed = PROBE_FAILED
    InsufficientSpace = INSUFFICIENT_SPACE
    ToolMissing = TOOL_MISSING
    InvalidSourceGeometry = INVALID_SOURCE_GEOMETRY


@dataclass
class ImageQualitySignals:
    file_size_bytes: int = 0
    width: int = 0
    height: int = 0
    #: True only for lossy image formats (JPEG in the MVP).
    is_lossy: bool = False
    format: str = "JPEG"


@dataclass
class VideoQualitySignals:
    width: int = 0
    height: int = 0
    rotation: int = 0
    average_frame_rate: float | None = None
    bitrate_source: BitrateSource = BitrateSource.NONE
    #: Video stream bitrate: ffprobe stream.bit_rate or packet-size/duration estimate.
    video_bitrate_bps: int | None = None
    #: Container total bitrate. Only an upper bound for the video stream bitrate.
    total_bitrate_bps: int | None = None


@dataclass
class SourceQualityAssessment:
    tier: SourceQualityTier = SourceQualityTier.NORMAL
    signals: list[str] = field(default_factory=list)
    metrics: dict[str, float] = field(default_factory=dict)
    policy_version: str = QUALITY_POLICY_VERSION
    explanation: str = ""
    approximate: bool = False
    bitrate_source_label: str = ""
    display_width: int = 0
    display_height: int = 0
    bppf: float | None = None
    bpp: float | None = None


@dataclass
class EffectiveQuality:
    mode: MediaMode = MediaMode.IMAGE
    baseline: int = 0
    effective: int = 0
    adaptive_enabled: bool = False
    tier: SourceQualityTier = SourceQualityTier.NORMAL
    tier_bound: int | None = None
    source_quality_bound: int | None = None
    source_detail_p75: float | None = None
    reason: str = ""
    policy_version: str = QUALITY_POLICY_VERSION
    # v10 视频源质量自适应试编码选择结果。旧任务 JSON 缺少这些字段，读取时
    # 按 None 兼容；非自适应路径（adaptive off / low_quality / custom）保持 None。
    video_target_mode: str | None = None
    video_backend: str | None = None
    video_native_mode: str | None = None
    video_native_value: int | None = None
    video_canonical_crf: int | None = None
    video_x265_preset: str | None = None
    video_nvenc_tune: str | None = None
    video_metric: str | None = None
    video_metric_mean: float | None = None
    video_metric_min_window: float | None = None
    video_metric_frames: int | None = None
    video_mean_threshold: float | None = None
    video_min_window_threshold: float | None = None
    video_secondary_metric: str | None = None
    video_secondary_metric_mean: float | None = None
    video_secondary_metric_min_window: float | None = None
    video_secondary_metric_frames: int | None = None
    video_secondary_mean_threshold: float | None = None
    video_secondary_min_window_threshold: float | None = None
    video_predicted_output_bytes: int | None = None
    video_predicted_saving_ratio: float | None = None
    video_estimate_is_estimate: bool | None = None
    video_estimate_note: str | None = None
    video_selection_fallback: bool | None = None
    video_selection_fallback_reason: str | None = None
    video_selection_cancelled: bool | None = None
    video_selection_skipped: bool | None = None
    video_selection_skip_reason: str | None = None
    video_selection_reason: str | None = None
    video_selection_seconds: float | None = None


@dataclass
class MetadataComparisonResult:
    passed: bool
    missing_fields: list[str] = field(default_factory=list)
    changed_fields: list[str] = field(default_factory=list)

    @classmethod
    def ok(cls) -> "MetadataComparisonResult":
        return cls(True, [], [])

    @property
    def summary(self) -> str:
        if self.passed:
            return "metadata ok"
        return (
            f"metadata check failed: missing=[{', '.join(self.missing_fields)}] "
            f"changed=[{', '.join(self.changed_fields)}]"
        )

    # C# names for callers that follow the original API spelling.
    Summary = summary

    Ok = ok


MetadataComparisonResult.OK = MetadataComparisonResult(True, [], [])
MetadataComparisonResult.Ok = MetadataComparisonResult.OK


@dataclass
class ImageHeader:
    width: int
    height: int
    bit_depth: int
    has_alpha: bool
    is_hdr: bool
    is_animated: bool

    @property
    def pixel_count(self) -> int:
        return max(0, self.width) * max(0, self.height)

    PixelCount = pixel_count


@dataclass
class VideoStreamInfo:
    index: int = 0
    codec_name: str = ""
    codec_tag: str = ""
    profile: str = ""
    width: int = 0
    height: int = 0
    pixel_format: str = ""
    average_frame_rate: float | None = None
    real_frame_rate: float | None = None
    duration_seconds: float | None = None
    bit_rate: int | None = None
    bit_depth: int = 0
    rotation: int = 0
    color_primaries: str = ""
    color_transfer: str = ""
    color_space: str = ""
    color_range: str = ""
    has_mastering_display_metadata: bool = False
    has_content_light_level: bool = False
    #: Canonical frame-side-data values for HDR SEI verification (empty when absent).
    mastering_display_metadata: str = ""
    content_light_level: str = ""
    is_dolby_vision: bool = False
    tags: dict[str, str] = field(default_factory=dict)
    #: Video-stream bitrate estimated by sampling packet sizes (no stream bit_rate).
    packet_bit_rate: int | None = None

    @property
    def is_hdr(self) -> bool:
        return (
            self.color_transfer in ("smpte2084", "arib-std-b67")
            or self.has_mastering_display_metadata
            or self.has_content_light_level
        )

    IsHdr = is_hdr


@dataclass
class AudioStreamInfo:
    index: int = 0
    codec_name: str = ""
    info_tag: str = ""
    channels: int = 0
    sample_rate: int = 0
    duration_seconds: float | None = None
    tags: dict[str, str] = field(default_factory=dict)
    profile: str = ""
    bit_rate: int | None = None


@dataclass
class SubtitleStreamInfo:
    index: int = 0
    codec_name: str = ""
    tags: dict[str, str] = field(default_factory=dict)


@dataclass
class ChapterInfo:
    start_seconds: float = 0.0
    end_seconds: float = 0.0
    title: str = ""


@dataclass
class VideoProbe:
    """Everything verified for a video file (from ``ffprobe -print_format json``)."""

    format_name: str = ""
    size_bytes: int = 0
    duration_seconds: float = 0.0
    total_bit_rate: int | None = None
    video_streams: list[VideoStreamInfo] = field(default_factory=list)
    audio_streams: list[AudioStreamInfo] = field(default_factory=list)
    subtitle_streams: list[SubtitleStreamInfo] = field(default_factory=list)
    chapters: list[ChapterInfo] = field(default_factory=list)
    attachment_stream_count: int = 0
    data_stream_count: int = 0
    tags: dict[str, str] = field(default_factory=dict)

    @property
    def primary_video(self) -> VideoStreamInfo | None:
        return self.video_streams[0] if len(self.video_streams) > 0 else None

    @property
    def is_hdr(self) -> bool:
        primary = self.primary_video
        return primary is not None and primary.is_hdr

    @property
    def is_dolby_vision(self) -> bool:
        return any(video.is_dolby_vision for video in self.video_streams)

    PrimaryVideo = primary_video
    IsHdr = is_hdr
    IsDolbyVision = is_dolby_vision


@dataclass
class OutputPaths:
    original_path: str
    final_output_path: str
    backup_path: str | None
    cleanup_target_path: str
    is_same_name_video: bool


@dataclass
class QualityPolicySnapshot:
    version: str = ""
    thresholds: dict[str, float] = field(default_factory=dict)
    image_floors: dict[str, int] = field(default_factory=dict)
    video_caps: dict[str, int] = field(default_factory=dict)
    notes: str = ""
    presets: dict[str, dict[str, int | None]] = field(default_factory=dict)


@dataclass
class JobCounts:
    converted: int = 0
    cleaned: int = 0
    failed: int = 0
    skipped: int = 0
    cleanup_failed: int = 0
    cancelled: int = 0
    pending_cleanup: int = 0
    released_bytes: int = 0
    converted_source_bytes: int = 0
    pending_cleanup_bytes: int = 0
    trashed_bytes: int = 0


@dataclass
class SpaceEstimateItem:
    source_bytes: int
    effective_quality_or_crf: int
    mode: MediaMode
    #: Optional context for the segmented preflight space model.
    source_kind: str = ""
    jpeg_quality: int | None = None
    source_codec: str = ""
    bppf: float | None = None
    pixel_count: float = 0.0
    fps: float | None = None
    duration_seconds: float | None = None
    passthrough_bytes: int = 0
    preset: str = ""
    x265_preset: str = ""
    hardware_backend: str = ""
    high_bit_depth: bool = False


@dataclass
class SpaceEstimate:
    peak_bytes: int
    estimated_output_bytes: int
    source_bytes: int
    explanation: str
    estimated_output_bytes_low: int = 0
    estimated_output_bytes_high: int = 0


__all__ = [
    "QUALITY_POLICY_VERSION",
    "MediaMode",
    "CleanupMode",
    "JobStatus",
    "FileState",
    "SourceQualityTier",
    "BitrateSource",
    "MediaKind",
    "ErrorCodes",
    "ImageQualitySignals",
    "VideoQualitySignals",
    "SourceQualityAssessment",
    "EffectiveQuality",
    "MetadataComparisonResult",
    "ImageHeader",
    "VideoStreamInfo",
    "AudioStreamInfo",
    "SubtitleStreamInfo",
    "ChapterInfo",
    "VideoProbe",
    "OutputPaths",
    "QualityPolicySnapshot",
    "JobCounts",
    "SpaceEstimateItem",
    "SpaceEstimate",
]
