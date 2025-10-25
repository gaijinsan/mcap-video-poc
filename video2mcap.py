import argparse
import av
import base64
import json
import os
import sys
import typing
from pathlib import Path
from mcap.writer import Writer
from mcap.well_known import SchemaEncoding, MessageEncoding

def verify_no_b_frames(filepath: typing.Union[str, Path]):
    """
    Decodes the video to reliably check for B-frames.
    Raises ValueError if a B-frame is found.
    """
    bidirectional = 3
    try:
        with av.open(filepath) as container:
            stream = container.streams.video[0]
            for frame in container.decode(stream):
                if frame.pict_type == bidirectional:
                    # Get timestamp for a helpful error message
                    ts = float(frame.pts * frame.time_base)
                    raise ValueError(f"B-frame detected at {ts:.2f}s. "
                                     "Please re-encode without B-frames.")

    except Exception as e:
        print(f"Error: {e}")
        raise

def packet_reader(vid_path: typing.Union[str, Path]):
    """
    Yields (timestamp_tuple, data_blob) for each frame.
    Data is in Annex B format w/ SPS/PPS on keyframes.
    """

    stat_result = os.stat(vid_path)
    video_start_time_sec = stat_result.st_mtime

    with av.open(vid_path) as container:
        video_stream = container.streams.video[0]

        # automatically converts from AVCC to Annex B and prepends the SPS/PPS to keyframes
        bsf = av.BitStreamFilterContext("h264_mp4toannexb", video_stream)

        sec, nsec = 0, 0

        for packet in container.demux(video_stream):

            annex_b_packets = bsf.filter(packet)
            if not annex_b_packets:
                continue

            output_pts = annex_b_packets[0].pts
            if output_pts is None:
                continue

            data_blob = b"".join(annex_b_packets)

            frame_offset_sec = float(output_pts * video_stream.time_base)
            frame_unix_time_sec = video_start_time_sec + frame_offset_sec
            sec = int(frame_unix_time_sec)
            nsec = int((frame_unix_time_sec % 1) * 1E9)

            data_b64 = base64.b64encode(data_blob).decode("utf-8")

            yield (sec, nsec, data_b64)

        flushed_packets = bsf.filter(None)
        data_blob = b"".join(flushed_packets)
        if data_blob:
            # Re-use the last known timestamp for any final flushed data
            data_b64 = base64.b64encode(data_blob).decode("utf-8")
            yield (sec, nsec, data_b64)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("invid")
    parser.add_argument("--skipverify", action="store_true")
    parser.add_argument("output")
    args = parser.parse_args()

    try:
        if not args.skipverify:
            verify_no_b_frames(args.invid)
    except ValueError as e:
        print(f"Error: {e}")
        sys.exit(1)

    with open(args.output, "wb") as f:
        writer = Writer(f)
        writer.start()

        try:
            for sec, nsec, data_b64 in packet_reader(args.invid):
                compvideo = {}
                compvideo["frame_id"] = "front_cam"
                compvideo["format"] = "h264"
                compvideo["timestamp"] = {
                    "sec": sec,
                    "nsec": nsec
                }
                compvideo["data"] = data_b64

                with open(Path(__file__).parent / "CompressedVideo.json", "rb") as f:
                    schema = f.read()

                    schema_id = writer.register_schema(
                        name="foxglove.CompressedVideo",
                        encoding=SchemaEncoding.JSONSchema,
                        data=schema,
                    )

                    channel_id = writer.register_channel(
                        topic="compressedvideo",
                        message_encoding=MessageEncoding.JSON,
                        schema_id=schema_id,
                    )

                writer.add_message(
                    channel_id,
                    log_time=(sec * 1_000_000_000) + nsec,
                    data=json.dumps(compvideo).encode("utf-8"),
                    publish_time=(sec * 1_000_000_000) + nsec,
                )

                writer.finish()

        except (av.error.OptionNotFoundError, av.error.ValueError) as e:
            print("Error: Failed to set up the 'h264_mp4toannexb' filter.")
            print("Make sure your PyAV/FFmpeg build includes this filter.")
            print(e)

if __name__ == "__main__":
    main()
