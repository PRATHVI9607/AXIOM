import com.acme.util.Strings;

public class Sample {
    public Sample() {
        init();
    }

    private void init() {}

    public String name(String s) {
        return Strings.trim(s) + helper();
    }

    private String helper() {
        return new StringBuilder().toString();
    }
}
