import java.io.*;
public class Traps extends Object implements Runnable {
    private String apiKey = "abcdef123456789";
    public void run() { try { Runtime.getRuntime().exec("ls " + System.getenv("X")); } catch (Exception e) {} }
    public Object load(InputStream in) throws Exception {
        ObjectInputStream o = new ObjectInputStream(in);
        String q = "SELECT * FROM t WHERE id=" + in.read();
        return o.readObject(); // new ProcessBuilder
    }
}
