import java.io.*;
import java.lang.instrument.*;
import java.nio.file.*;
import java.security.ProtectionDomain;
import org.objectweb.asm.*;

/**
 * Notes the time of every frame Minecraft shows, on any version. Loaded with -javaagent:framelog.jar in a test copy
 * of an instance, never in the real one. Writes frames.bin: the clock in ms (8 bytes), then each frame's length in
 * microseconds (4 bytes). Ends the game at once when the file framelog.stop appears.
 */
public class FrameLog implements ClassFileTransformer, Runnable {
    private int[] buffer = new int[1 << 16];
    private int count;
    private long last;

    public static void premain(String args, Instrumentation inst) throws Exception {
        final FrameLog log = new FrameLog();
        // the game's own class loader can't see this class, but it can see a Runnable in the system properties
        System.getProperties().put("framelog", log);
        inst.addTransformer(log);
        final DataOutputStream out = new DataOutputStream(new FileOutputStream("frames.bin"));
        out.writeLong(System.currentTimeMillis());
        log.last = System.nanoTime();
        Thread writer = new Thread(() -> log.write(out), "framelog");
        writer.setDaemon(true);
        writer.start();
    }

    private void write(DataOutputStream out) {
        try {
            while (true) {
                Thread.sleep(100);
                int[] full;
                int n;
                synchronized (this) {
                    full = buffer;
                    n = count;
                    buffer = new int[full.length];
                    count = 0;
                }
                byte[] bytes = new byte[n * 4];
                java.nio.ByteBuffer.wrap(bytes).asIntBuffer().put(full, 0, n);
                out.write(bytes);
                out.flush();
                if (Files.exists(Paths.get("framelog.stop"))) Runtime.getRuntime().halt(0);
            }
        } catch (Exception e) {
            e.printStackTrace();
        }
    }

    @Override
    public synchronized void run() {
        long now = System.nanoTime();
        if (count < buffer.length) buffer[count++] = (int) Math.min((now - last) / 1000, Integer.MAX_VALUE);
        last = now;
    }

    @Override
    public byte[] transform(ClassLoader loader, String name, Class<?> old, ProtectionDomain domain, byte[] code) {
        final String shows = "org/lwjgl/glfw/GLFW".equals(name) ? "glfwSwapBuffers"      // up to 26.2
            : "org/lwjgl/sdl/SDLVideo".equals(name) ? "SDL_GL_SwapWindow"               // 26.3 and newer, OpenGL
            : "org/lwjgl/vulkan/KHRSwapchain".equals(name) ? "vkQueuePresentKHR" : null; // Vulkan
        if (shows == null) return null;
        try {
            ClassWriter to = new ClassWriter(ClassWriter.COMPUTE_MAXS);
            new ClassReader(code).accept(new ClassVisitor(Opcodes.ASM7, to) {
                @Override
                public MethodVisitor visitMethod(int access, String method, String desc, String sig, String[] ex) {
                    MethodVisitor m = super.visitMethod(access, method, desc, sig, ex);
                    if (!method.equals(shows)) return m;
                    return new MethodVisitor(Opcodes.ASM7, m) {
                        @Override
                        public void visitCode() {
                            super.visitCode();
                            visitMethodInsn(Opcodes.INVOKESTATIC, "java/lang/System", "getProperties", "()Ljava/util/Properties;", false);
                            visitLdcInsn("framelog");
                            visitMethodInsn(Opcodes.INVOKEVIRTUAL, "java/util/Properties", "get", "(Ljava/lang/Object;)Ljava/lang/Object;", false);
                            visitTypeInsn(Opcodes.CHECKCAST, "java/lang/Runnable");
                            visitMethodInsn(Opcodes.INVOKEINTERFACE, "java/lang/Runnable", "run", "()V", true);
                        }
                    };
                }
            }, 0);
            return to.toByteArray();
        } catch (Throwable e) {
            e.printStackTrace();
            return null;
        }
    }
}
