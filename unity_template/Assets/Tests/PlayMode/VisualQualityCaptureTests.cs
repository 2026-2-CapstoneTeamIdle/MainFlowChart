using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Text;
using NUnit.Framework;
using TeamIdle.GameTemplate.Common;
using UnityEngine;
using UnityEngine.SceneManagement;
using UnityEngine.TestTools;

namespace TeamIdle.GameTemplate.VisualTests
{
    /// <summary>
    /// Read-only visual QA evidence capture. The host converts PPM files to PNG and invokes a VLM.
    /// </summary>
    public sealed class VisualQualityCaptureTests
    {
        private const string ScenePath = "Assets/Scenes/Bootstrap.unity";
        private const int Width = 1280;
        private const int Height = 720;

        [Serializable]
        private sealed class CaptureRecord
        {
            public string captureId;
            public string filename;
            public string label;
            public float seconds;
            public string sequenceId;
            public int frameIndex = -1;
            public string direction;
        }

        [Serializable]
        private sealed class CaptureManifest
        {
            public List<CaptureRecord> captures = new();
        }

        [UnityTest]
        [Category("VisualQuality")]
        public IEnumerator CaptureTimedAndDirectionalFrames()
        {
            var outputDirectory = Environment.GetEnvironmentVariable(
                "MAINFLOW_VISUAL_QUALITY_CAPTURE_DIR"
            );
            var manifestPath = Environment.GetEnvironmentVariable(
                "MAINFLOW_VISUAL_QUALITY_MANIFEST"
            );
            Assert.That(outputDirectory, Is.Not.Null.And.Not.Empty);
            Assert.That(manifestPath, Is.Not.Null.And.Not.Empty);
            Directory.CreateDirectory(outputDirectory);
            Directory.CreateDirectory(Path.GetDirectoryName(manifestPath));

            yield return SceneManager.LoadSceneAsync(ScenePath, LoadSceneMode.Single);
            Screen.SetResolution(Width, Height, false);
            for (var frame = 0; frame < 30; frame++)
            {
                yield return null;
            }

            Assert.That(Camera.main, Is.Not.Null, "Bootstrap scene needs a MainCamera.");
            var manifest = new CaptureManifest();
            var startedAt = Time.realtimeSinceStartup;
            InputAdapterModule.TestInputEnabled = true;
            InputAdapterModule.TestMovement = Vector2.zero;
            try
            {
                yield return new WaitForSecondsRealtime(3f);
                Capture(Camera.main, outputDirectory, manifest, "game_3s", "game_3s", startedAt);
                yield return new WaitForSecondsRealtime(2f);
                Capture(Camera.main, outputDirectory, manifest, "game_5s", "game_5s", startedAt);
                yield return new WaitForSecondsRealtime(5f);
                Capture(Camera.main, outputDirectory, manifest, "game_10s", "game_10s", startedAt);

                var sequenceId = Guid.NewGuid().ToString("N");
                var directions = new[]
                {
                    ("up", Vector2.up),
                    ("right", Vector2.right),
                    ("down", Vector2.down),
                    ("left", Vector2.left),
                };
                var frameIndex = 0;
                foreach (var (direction, movement) in directions)
                {
                    InputAdapterModule.TestMovement = movement;
                    for (var localFrame = 0; localFrame < 7; localFrame++)
                    {
                        yield return new WaitForSecondsRealtime(0.1f);
                        Capture(
                            Camera.main,
                            outputDirectory,
                            manifest,
                            $"motion_{frameIndex:00}",
                            "game_motion",
                            startedAt,
                            sequenceId,
                            frameIndex,
                            direction
                        );
                        frameIndex++;
                    }
                }
            }
            finally
            {
                InputAdapterModule.TestMovement = Vector2.zero;
                InputAdapterModule.TestInputEnabled = false;
            }

            Assert.That(manifest.captures.Count, Is.EqualTo(31));
            File.WriteAllText(manifestPath, JsonUtility.ToJson(manifest, true));
        }

        private static void Capture(
            Camera camera,
            string outputDirectory,
            CaptureManifest manifest,
            string captureId,
            string label,
            float startedAt,
            string sequenceId = null,
            int frameIndex = -1,
            string direction = null
        )
        {
            var filename = captureId + ".ppm";
            CaptureCamera(camera, Path.Combine(outputDirectory, filename), Width, Height);
            manifest.captures.Add(
                new CaptureRecord
                {
                    captureId = captureId,
                    filename = filename,
                    label = label,
                    seconds = Time.realtimeSinceStartup - startedAt,
                    sequenceId = sequenceId,
                    frameIndex = frameIndex,
                    direction = direction,
                }
            );
        }

        private static void CaptureCamera(Camera camera, string outputPath, int width, int height)
        {
            foreach (
                var canvas in UnityEngine.Object.FindObjectsByType<Canvas>(FindObjectsSortMode.None)
            )
            {
                if (canvas.renderMode != RenderMode.ScreenSpaceOverlay)
                {
                    continue;
                }

                canvas.renderMode = RenderMode.ScreenSpaceCamera;
                canvas.worldCamera = camera;
                canvas.planeDistance = 1f;
            }

            var renderTexture = new RenderTexture(width, height, 24, RenderTextureFormat.ARGB32);
            Canvas.ForceUpdateCanvases();
            var previousActive = RenderTexture.active;
            var previousTarget = camera.targetTexture;
            var texture = new Texture2D(width, height, TextureFormat.RGB24, false);
            try
            {
                camera.targetTexture = renderTexture;
                RenderTexture.active = renderTexture;
                camera.Render();
                texture.ReadPixels(new Rect(0, 0, width, height), 0, 0);
                texture.Apply();
                WritePpm(outputPath, width, height, texture.GetPixels32());
            }
            finally
            {
                camera.targetTexture = previousTarget;
                RenderTexture.active = previousActive;
                UnityEngine.Object.DestroyImmediate(texture);
                UnityEngine.Object.DestroyImmediate(renderTexture);
            }
        }

        private static void WritePpm(string path, int width, int height, Color32[] pixels)
        {
            using var stream = File.Create(path);
            var header = Encoding.ASCII.GetBytes($"P6\n{width} {height}\n255\n");
            stream.Write(header, 0, header.Length);
            for (var y = height - 1; y >= 0; y--)
            {
                for (var x = 0; x < width; x++)
                {
                    var pixel = pixels[y * width + x];
                    stream.WriteByte(pixel.r);
                    stream.WriteByte(pixel.g);
                    stream.WriteByte(pixel.b);
                }
            }
        }
    }
}
